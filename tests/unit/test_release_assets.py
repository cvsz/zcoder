"""Exercise the release workflow locally without publishing anything."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
RELEASE = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
STEPS = {step.get("name"): step for step in RELEASE["jobs"]["publish-release"]["steps"]}
VERSION = next(s for s in RELEASE["jobs"]["build-python-dist"]["steps"] if s.get("id") == "version")
STAGE = STEPS["Validate and stage release assets"]["run"]
CHECKSUM = STEPS["Generate checksums"]["run"]


class ReleaseAssetsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "release-inputs"
        self.target = self.root / "release-assets"
        self.linux = self.source / "binary-linux/zcoder-linux-x86_64"
        self.windows = self.source / "binary-windows/zcoder-windows-x86_64.exe"
        self.wheel = self.source / "python-dist/zcoder-1.60.9-py3-none-any.whl"
        self.sdist = self.source / "python-dist/zcoder-1.60.9.tar.gz"
        for path in (self.linux, self.windows, self.wheel, self.sdist):
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"fixture")
        self.env = dict(os.environ, RUNNER_TEMP=str(self.root), PACKAGE_VERSION="1.60.9")

    def execute(self, script, *, success=True):
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=self.root, env=self.env, capture_output=True, text=True
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

    def test_publisher_contract(self):
        self.assertEqual(RELEASE["concurrency"]["group"], "release-" + RELEASE["env"]["RELEASE_TAG"])
        self.assertFalse(RELEASE["concurrency"]["cancel-in-progress"])
        download = STEPS["Download build artifacts separately"]["with"]
        self.assertEqual(download["pattern"], "{python-dist,binary-linux,binary-windows}")
        self.assertFalse(download["merge-multiple"])
        publish = STEPS["Create GitHub Release"]["with"]
        self.assertTrue(publish["fail_on_unmatched_files"])
        self.assertEqual(publish["files"], STEPS["Attest release provenance"]["with"]["subject-path"])

    def test_normalize_tag(self):
        output = self.root / "output"
        self.env.update(GITHUB_OUTPUT=str(output), RELEASE_TAG="v1.60.9-rc.1")
        self.execute(VERSION["run"])
        self.assertEqual(output.read_text().strip(), "version=1.60.9rc1")

    def test_six_assets_and_five_verified_hashes(self):
        self.execute(STAGE)
        (self.target / "sbom.spdx.json").write_bytes(b"{}")
        self.execute(CHECKSUM)
        self.assertEqual(len(list(self.target.iterdir())), 6)
        self.assertEqual(len((self.target / "SHA256SUMS.txt").read_text().splitlines()), 5)
        (self.target / self.linux.name).write_bytes(b"changed")
        self.execute("cd release-assets && sha256sum --check --strict SHA256SUMS.txt", success=False)

    def test_missing_binary(self):
        self.windows.unlink()
        self.execute(STAGE, success=False)

    def test_empty_package(self):
        self.sdist.write_bytes(b"")
        self.execute(STAGE, success=False)

    def test_wrong_version(self):
        self.env["PACKAGE_VERSION"] = "1.60.8"
        self.execute(STAGE, success=False)

    def test_duplicate_before_flattening(self):
        (self.wheel.parent / self.linux.name).write_bytes(b"duplicate")
        self.execute(STAGE, success=False)

    def test_symlink(self):
        self.linux.unlink()
        self.linux.symlink_to(self.windows)
        self.execute(STAGE, success=False)

    def test_missing_or_empty_sbom(self):
        self.execute(STAGE)
        self.execute(CHECKSUM, success=False)
        (self.target / "sbom.spdx.json").touch()
        self.execute(CHECKSUM, success=False)

    def test_hidden_extra_file(self):
        self.execute(STAGE)
        (self.target / "sbom.spdx.json").write_bytes(b"{}")
        (self.target / ".unexpected").touch()
        self.execute(CHECKSUM, success=False)
