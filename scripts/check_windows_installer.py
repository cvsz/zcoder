"""Compile both NSIS variants using an inert payload; never run the setup files."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess  # nosec B404 - explicit local compiler invocation
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--makensis", default=shutil.which("makensis"))
    args = parser.parse_args()
    if not args.makensis:
        parser.error("NSIS compiler unavailable; provide --makensis PATH")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        parser.error("Expected a three-part project version")
    prefix = "/" if os.name == "nt" else "-"
    with tempfile.TemporaryDirectory(prefix="zcoder-installer-check-") as temporary:
        tmp = Path(temporary)
        payload = tmp / "not-executable.exe"
        payload.write_bytes(b"TEST FIXTURE ONLY - NEVER EXECUTE")
        for name, executable in (("ZCoder", "zcoder.exe"), ("ZCoder Desktop", "zcoder-desktop.exe")):
            output = tmp / f"{executable}.setup.exe"
            defines = {
                "PRODUCT_NAME": name,
                "PRODUCT_KEY": name,
                "PRODUCT_EXE": executable,
                "PRODUCT_VERSION": version,
                "PRODUCT_WIN_VERSION": f"{version}.0",
                "ZCODER_EXE": str(payload),
                "LICENSE_FILE": str(ROOT / "LICENSE"),
                "INSTALLER_OUT_FILE": str(output),
            }
            subprocess.run(  # nosec B603 - no shell; check output, never execute installer
                [
                    args.makensis,
                    f"{prefix}WX",
                    f"{prefix}V2",
                    *(f"{prefix}D{k}={v}" for k, v in defines.items()),
                    str(ROOT / "installer" / "windows" / "zcoder-installer.nsi"),
                ],
                check=True,
                cwd=ROOT,
            )
            with output.open("rb") as handle:
                if handle.read(2) != b"MZ":
                    raise RuntimeError(f"NSIS did not produce a PE setup file for {name}")
            print(f"{name}: NSIS compile passed; setup was not executed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
