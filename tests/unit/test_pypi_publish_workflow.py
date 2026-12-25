"""Regression guards for the opt-in, exact-candidate PyPI workflow."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
OTHER_SHA = "b" * 40


def _workflow(filename):
    return yaml.safe_load((ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8"))


def _step(job, name):
    return next(step for step in job["steps"] if step.get("name") == name)


def test_pypi_workflow_is_manual_and_validate_by_default():
    workflow = _workflow("zcoder-pypi.yml")
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["mode"] == {
        "description": "Validate only or publish to PyPI after production qualification",
        "type": "choice",
        "required": True,
        "default": "validate",
        "options": ["validate", "publish"],
    }
    assert inputs["tag"]["required"] is True
    assert inputs["candidate_sha"]["required"] is True
    assert workflow["permissions"] == {"contents": "read"}


def test_only_publish_job_can_request_oidc_and_it_requires_explicit_publish():
    jobs = _workflow("zcoder-pypi.yml")["jobs"]
    publish = jobs["publish"]
    assert publish["if"] == (
        "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.mode == 'publish' }}"
    )
    assert publish["needs"] == ["build"]
    assert publish["environment"]["name"] == "pypi"
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}
    assert not any("actions/checkout@" in step.get("uses", "") for step in publish["steps"])
    assert jobs["build"]["needs"] == ["qualify-release"]
    for name, job in jobs.items():
        if name != "publish":
            assert all(level == "read" for level in job["permissions"].values())


def test_exact_checkout_version_and_production_gates_are_preserved():
    jobs = _workflow("zcoder-pypi.yml")["jobs"]
    qualify, build, publish = (jobs[name] for name in ("qualify-release", "build", "publish"))
    for job in (qualify, build):
        checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    evidence = _step(qualify, "Await hosted checks on the exact release candidate")["run"]
    assert '--release-tag "$RELEASE_TAG"' in evidence
    assert "--await" in evidence
    assert "--exclude-check" not in evidence
    report = _step(qualify, "Report production qualification for validation")
    assert report["if"] == "inputs.mode == 'validate'"
    assert report["run"] == "python scripts/release_gate.py"
    production = _step(qualify, "Enforce production qualification")
    assert production["if"] == "inputs.mode == 'publish'"
    assert production["env"]["ZCODER_PITR_EVIDENCE_JSON"] == "${{ vars.ZCODER_PITR_EVIDENCE_JSON }}"
    assert production["run"] == "python scripts/release_gate.py --check"
    assert "twine check --strict" in _step(build, "Validate distribution metadata")["run"]
    assert _step(build, "Upload verified distributions")["with"]["name"] == (
        _step(publish, "Download verified distributions")["with"]["name"]
    )
    assert _step(publish, "Publish distributions to PyPI")["uses"].startswith("pypa/gh-action-pypi-publish@")


@pytest.fixture
def git_stub(tmp_path):
    """No real repository lookup or network connection occurs in these tests."""
    binary = tmp_path / "git"
    binary.write_text(
        "#!/bin/bash\n"
        'case "$1" in\n'
        "rev-parse) printf '%s\\n' \"$TEST_HEAD\" ;;\n"
        "ls-remote) printf '%s\\n' called >> \"$TEST_LOG\"; "
        'printf \'%s\' "$TEST_REFS"; exit "$TEST_REMOTE_STATUS" ;;\n'
        "*) exit 99 ;;\n"
        "esac\n"
    )
    binary.chmod(0o755)
    log = tmp_path / "remote.log"
    base = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": SHA,
        "GITHUB_REPOSITORY": "cvsz/zcoder",
        "CANDIDATE_SHA": SHA,
        "RELEASE_TAG": "v1.60.9",
        "PUBLISH_MODE": "validate",
        "TEST_HEAD": SHA,
        "TEST_LOG": str(log),
        "TEST_REFS": "",
        "TEST_REMOTE_STATUS": "2",
    }
    jobs = _workflow("zcoder-pypi.yml")["jobs"]

    def run(step_name="Validate release request", *, publish_job=False, **updates):
        source = _step(jobs["publish" if publish_job else "qualify-release"], step_name)["run"]
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", source],
            env={**base, **updates},
            capture_output=True,
            text=True,
            timeout=10,
        )

    return run, log


def test_validation_does_not_require_or_lookup_a_remote_tag(git_stub):
    run, log = git_stub
    result = run()
    assert result.returncode == 0, result.stderr
    assert not log.exists()


@pytest.mark.parametrize(
    "updates",
    [
        {"GITHUB_REF": "refs/heads/feature"},
        {"GITHUB_REF": "refs/tags/v1.60.9"},
        {"CANDIDATE_SHA": OTHER_SHA},
        {"CANDIDATE_SHA": "a" * 39},
        {"TEST_HEAD": OTHER_SHA},
        {"RELEASE_TAG": "v1.60.9; echo injected"},
        {"RELEASE_TAG": "v01.60.9"},
        {"RELEASE_TAG": "v1.60.9-beta"},
        {"PUBLISH_MODE": "upload"},
    ],
)
def test_invalid_requests_fail_before_remote_lookup(git_stub, updates):
    run, log = git_stub
    result = run(**updates)
    assert result.returncode != 0
    assert not log.exists()


@pytest.mark.parametrize(
    ("refs", "status", "expected_ok"),
    [
        (f"{SHA}\trefs/tags/v1.60.9\n", "0", True),
        (f"{OTHER_SHA}\trefs/tags/v1.60.9\n{SHA}\trefs/tags/v1.60.9^{{}}\n", "0", True),
        (f"{OTHER_SHA}\trefs/tags/v1.60.9\n", "0", False),
        (f"{SHA}\trefs/tags/v1.60.9\n{OTHER_SHA}\trefs/tags/v1.60.9^{{}}\n", "0", False),
        ("", "2", False),
        (f"{SHA}\trefs/tags/v1.60.90\n", "0", False),
        (f"{SHA}\trefs/tags/v1.60.9^{{}}\n", "0", False),
        (f"{SHA}\trefs/tags/v1.60.9\n{SHA}\trefs/tags/v1.60.9\n", "0", False),
    ],
)
def test_publish_requires_the_exact_remote_tag(git_stub, refs, status, expected_ok):
    run, log = git_stub
    result = run(PUBLISH_MODE="publish", TEST_REFS=refs, TEST_REMOTE_STATUS=status)
    assert (result.returncode == 0) is expected_ok, result.stderr
    assert log.read_text() == "called\n"


@pytest.mark.parametrize("matches", [True, False])
def test_publisher_rechecks_remote_tag_before_token_use(git_stub, matches):
    run, log = git_stub
    sha = SHA if matches else OTHER_SHA
    result = run(
        "Recheck remote release tag",
        publish_job=True,
        PUBLISH_MODE="publish",
        TEST_REFS=f"{sha}\trefs/tags/v1.60.9\n",
        TEST_REMOTE_STATUS="0",
    )
    assert (result.returncode == 0) is matches, result.stderr
    assert log.read_text() == "called\n"


@pytest.mark.parametrize(
    ("filename", "job", "step", "tag_arg"),
    [
        ("release.yml", "qualify-release", "Await hosted checks on the release candidate", "$RELEASE_TAG"),
        ("release-gate.yml", "release-gate", "Enforce production release qualification", "$GITHUB_REF_NAME"),
    ],
)
def test_other_release_gates_reject_tag_version_mismatch(filename, job, step, tag_arg):
    command = _step(_workflow(filename)["jobs"][job], step)["run"]
    assert f'--release-tag "{tag_arg}"' in command
    assert "--await" in command
