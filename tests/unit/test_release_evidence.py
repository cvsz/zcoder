"""Release gate must stay fail-closed unless evidence is bound to the exact
candidate commit that the working tree is checked out at."""

import json
import subprocess
from datetime import UTC, datetime

import pytest

from zcoder.services import release_gate as release_gate_module
from zcoder.services.release_gate import GateVerdict, ProductionReleaseGate


def _head_sha() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def evidence_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(release_gate_module, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(ProductionReleaseGate, "_working_tree_dirty", staticmethod(lambda: False))
    return tmp_path


def _valid_evidence(sha: str, checks: dict) -> dict:
    return {
        "schema": 1,
        "imported_at": 0.0,
        "sha": sha,
        "version": "1.41.0",
        "version_sources": {"pyproject": "1.41.0", "main": "1.41.0", "init": "1.41.0"},
        "checks": checks,
    }


def _required_check(name: str, conclusion: str = "success") -> dict:
    return {"id": "1", "conclusion": conclusion, "html_url": f"https://example.test/{name}"}


def _write_evidence(path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")


def _pitr_evidence(sha: str) -> dict:
    return {
        "schema": 2,
        "sha": sha,
        "environment": "production",
        "attestation_source": "operations",
        "production_wal_target": "production-object-storage:zcoder-wal",
        "wal_archive_verified": True,
        "isolated_recovery_verified": True,
        "restore_drill_passed": True,
        "application_data_validation_passed": True,
        "recovery_target_time_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tested_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "evidence_ref": "change-record:DR-2026-10",
        "evidence_sha256": "a" * 64,
    }


def _gate(verdicts: set[GateVerdict] | None = None) -> ProductionReleaseGate:
    gate = ProductionReleaseGate()
    verdicts = verdicts or set()
    if GateVerdict.PASS in verdicts:
        assert gate.gates["FINAL"].verdict == GateVerdict.PASS
    if GateVerdict.UNKNOWN in verdicts:
        assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN
    return gate


def test_gate_stays_unknown_without_evidence(evidence_dir):
    gate = ProductionReleaseGate()
    for name in ("VERSION_INTEGRITY", "TEST_ACCOUNTING", "PITR", "SECURITY", "FINAL"):
        assert gate.gates[name].verdict == GateVerdict.UNKNOWN


def test_gate_promotes_from_evidence_bound_to_head(evidence_dir, monkeypatch):
    sha = _head_sha()
    checks = {
        name: _required_check(name)
        for name in (
            "lint",
            "test (3.12)",
            "test (3.13)",
            "security",
            "Analyze Python Code Security",
            "Bandit and pip-audit",
            "Dependency Review & Vulnerability Check",
            "Gitleaks secret scan",
            "docker-build",
            "Production Release Gate Audit",
            "Validate TypeScript SDK & Types",
            "lock-check",
            "sync-locked",
        )
    }
    record = _valid_evidence(sha, checks)
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", record)
    monkeypatch.setenv("ZCODER_PITR_EVIDENCE_JSON", json.dumps(_pitr_evidence(sha)))

    gate = ProductionReleaseGate()
    for name in (
        "VERSION_INTEGRITY",
        "TEST_ACCOUNTING",
        "PITR",
        "SECURITY",
        "FINAL",
    ):
        assert gate.gates[name].verdict == GateVerdict.PASS, name
        assert f"bound to release-candidate {sha[:12]}" in gate.gates[name].notes
    # The documented WAL-target limitation stays on the record after promotion.
    assert "external object storage target" in " ".join(gate.gates["PITR"].limitations)


def test_pitr_stays_unknown_without_operational_restore_evidence(evidence_dir, monkeypatch):
    monkeypatch.delenv("ZCODER_PITR_EVIDENCE_JSON", raising=False)
    sha = _head_sha()
    checks = {
        name: _required_check(name)
        for name in (
            "test (3.12)",
            "test (3.13)",
        )
    }
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))

    gate = ProductionReleaseGate()

    assert gate.gates["PITR"].verdict == GateVerdict.UNKNOWN
    assert "restore drill" in " ".join(gate.gates["PITR"].limitations)


def test_local_pitr_evidence_file_cannot_qualify_production_gate(evidence_dir, monkeypatch):
    monkeypatch.delenv("ZCODER_PITR_EVIDENCE_JSON", raising=False)
    sha = _head_sha()
    checks = {name: _required_check(name) for name in ("test (3.12)", "test (3.13)")}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))
    # A local drill can prove the mechanics of recovery, but not production
    # archive ownership or Operations-controlled restore validation.
    _write_evidence(evidence_dir / f"pitr-qualification-{sha[:8]}.json", _pitr_evidence(sha))

    gate = ProductionReleaseGate()

    assert gate.gates["PITR"].verdict == GateVerdict.UNKNOWN


def test_final_stays_unknown_until_production_pitr_is_qualified(evidence_dir, monkeypatch):
    monkeypatch.delenv("ZCODER_PITR_EVIDENCE_JSON", raising=False)
    sha = _head_sha()
    names = {
        name for requirements in release_gate_module._PROMOTION_REQUIREMENTS.values() for name in requirements
    }
    checks = {name: _required_check(name) for name in names}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))

    gate = ProductionReleaseGate()

    assert gate.gates["PITR"].verdict == GateVerdict.UNKNOWN
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN
    assert gate.gates["FINAL"].evidence_level == release_gate_module.EvidenceLevel.E0_CODE_EXISTS
    assert "production PITR evidence" in gate.gates["FINAL"].notes


def test_pitr_rejects_stale_or_unverifiable_operational_evidence(evidence_dir, monkeypatch):
    sha = _head_sha()
    checks = {name: _required_check(name) for name in ("test (3.12)", "test (3.13)")}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))
    record = _pitr_evidence(sha)
    record["tested_at"] = "2020-01-01T00:00:00Z"
    record["evidence_sha256"] = "invalid"
    monkeypatch.setenv("ZCODER_PITR_EVIDENCE_JSON", json.dumps(record))

    gate = ProductionReleaseGate()

    assert gate.gates["PITR"].verdict == GateVerdict.UNKNOWN


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema", 1),
        ("environment", "local"),
        ("attestation_source", "developer"),
        ("production_wal_target", ""),
        ("isolated_recovery_verified", False),
        ("application_data_validation_passed", False),
        ("recovery_target_time_utc", "not-a-time"),
    ],
)
def test_pitr_requires_production_operations_attestation(evidence_dir, monkeypatch, field, value):
    sha = _head_sha()
    checks = {name: _required_check(name) for name in ("test (3.12)", "test (3.13)")}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))
    record = _pitr_evidence(sha)
    record[field] = value
    monkeypatch.setenv("ZCODER_PITR_EVIDENCE_JSON", json.dumps(record))

    gate = ProductionReleaseGate()

    assert gate.gates["PITR"].verdict == GateVerdict.UNKNOWN


def test_gate_stays_unknown_when_worktree_is_dirty(evidence_dir, monkeypatch):
    sha = _head_sha()
    checks = {"lint": _required_check("lint")}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))
    monkeypatch.setattr(ProductionReleaseGate, "_working_tree_dirty", staticmethod(lambda: True))

    gate = ProductionReleaseGate()

    assert gate.gates["VERSION_INTEGRITY"].verdict == GateVerdict.UNKNOWN


def test_gate_ignores_stale_evidence_bound_to_another_sha(evidence_dir):
    stale = _valid_evidence(
        "0" * 40,
        {"lint": _required_check("lint")},
    )
    _write_evidence(evidence_dir / "release-evidence-00000000.json", stale)

    gate = ProductionReleaseGate()
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN


def test_gate_rejects_evidence_with_failed_check(evidence_dir):
    sha = _head_sha()
    checks = {
        "lint": _required_check("lint", conclusion="failure"),
        "test (3.12)": _required_check("test (3.12)"),
        "test (3.13)": _required_check("test (3.13)"),
        "security": _required_check("security"),
        "Analyze Python Code Security": _required_check("Analyze Python Code Security"),
        "Bandit and pip-audit": _required_check("Bandit and pip-audit"),
        "Dependency Review & Vulnerability Check": _required_check("Dependency Review & Vulnerability Check"),
        "Gitleaks secret scan": _required_check("Gitleaks secret scan"),
        "docker-build": _required_check("docker-build"),
        "Production Release Gate Audit": _required_check("Production Release Gate Audit"),
        "Validate TypeScript SDK & Types": _required_check("Validate TypeScript SDK & Types"),
        "lock-check": _required_check("lock-check"),
        "sync-locked": _required_check("sync-locked"),
    }
    record = _valid_evidence(sha, checks)
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", record)

    gate = ProductionReleaseGate()
    assert gate.gates["SECURITY"].verdict == GateVerdict.UNKNOWN


def test_gate_rejects_malformed_evidence(evidence_dir):
    sha = _head_sha()
    path = evidence_dir / f"release-evidence-{sha[:8]}.json"
    path.write_text("{not valid json", encoding="utf-8")
    gate = ProductionReleaseGate()
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN

    # Wrong schema version or SHA binding is ignored as well.
    _write_evidence(path, _valid_evidence(sha, {"lint": _required_check("lint")}) | {"schema": 99})
    gate = ProductionReleaseGate()
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN


def test_partial_evidence_leaves_dependent_gate_unknown(evidence_dir):
    sha = _head_sha()
    # Only the SECURITY-required checks are present; TEST_ACCOUNTING/FINAL
    # must stay UNKNOWN because their required checks are missing.
    checks = {
        "security": _required_check("security"),
        "Analyze Python Code Security": _required_check("Analyze Python Code Security"),
        "Bandit and pip-audit": _required_check("Bandit and pip-audit"),
        "Dependency Review & Vulnerability Check": _required_check("Dependency Review & Vulnerability Check"),
        "Gitleaks secret scan": _required_check("Gitleaks secret scan"),
    }
    record = _valid_evidence(sha, checks)
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", record)

    gate = ProductionReleaseGate()
    assert gate.gates["SECURITY"].verdict == GateVerdict.PASS
    assert gate.gates["TEST_ACCOUNTING"].verdict == GateVerdict.UNKNOWN
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN


def test_importer_version_integrity_detects_mismatch(tmp_path, monkeypatch):
    from scripts import import_release_evidence as importer

    fake_root = tmp_path
    (fake_root / "pyproject.toml").write_text('[project]\nversion = "1.41.1"\n', encoding="utf-8")
    src = fake_root / "src" / "zcoder"
    src.mkdir(parents=True)
    (src / "main.py").write_text(
        'from importlib.metadata import version\nVERSION = version("zcoder")\n', encoding="utf-8"
    )
    (src / "__init__.py").write_text('__version__ = "1.41.0"\n', encoding="utf-8")

    monkeypatch.setattr(importer, "REPO_ROOT", fake_root)
    with pytest.raises(importer.EvidenceImportError, match="version mismatch"):
        importer.verify_version_integrity()


def test_importer_verify_version_integrity_passes(tmp_path, monkeypatch):
    from scripts import import_release_evidence as importer

    fake_root = tmp_path
    (fake_root / "pyproject.toml").write_text('[project]\nversion = "1.41.0"\n', encoding="utf-8")
    src = fake_root / "src" / "zcoder"
    src.mkdir(parents=True)
    version_source = (
        "from importlib.metadata import version\n"
        "try:\n"
        '    {name} = version("zcoder")\n'
        "except Exception:\n"
        '    {name} = "0+unknown"\n'
    )
    (src / "main.py").write_text(version_source.format(name="VERSION"), encoding="utf-8")
    (src / "__init__.py").write_text(version_source.format(name="__version__"), encoding="utf-8")

    monkeypatch.setattr(importer, "REPO_ROOT", fake_root)
    values = importer.verify_version_integrity()
    assert values["version"] == "1.41.0"
    assert len(set(values.values())) == 1


def test_importer_version_integrity_accepts_runtime_metadata_lookup():
    from scripts import import_release_evidence as importer

    values = importer.verify_version_integrity()

    from importlib.metadata import version as installed_version

    assert values["version"] == installed_version("zcoder")
    assert len(set(values.values())) == 1


def test_default_evidence_dir_matches_importer_output():
    """The gate loader must read exactly where the importer writes.

    This binding is load-bearing: the anchor constant must resolve to the
    repository root at runtime (src/zcoder/services/release_gate.py ->
    <root>/docs/evidence), not to a nested src/docs directory that silently
    misses every imported record and keeps the gate fail-closed UNKNOWN.
    """
    importer = _gate_aware_importer()
    from pathlib import Path

    assert release_gate_module.EVIDENCE_DIR == importer.REPO_ROOT / "docs" / "evidence"
    # Class and module must observe the same directory (no stale copies).
    assert release_gate_module.ProductionReleaseGate._load_bound_evidence is not None
    assert Path(release_gate_module.__file__).resolve().parents[3] == importer.REPO_ROOT


def test_candidate_evidence_records_are_git_ignored():
    importer = _gate_aware_importer()
    for name in (
        "release-evidence-candidate.json",
        "pitr-local-drill-candidate.json",
    ):
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", str(importer.EVIDENCE_DIR / name)],
            cwd=importer.REPO_ROOT,
            check=False,
        )
        assert result.returncode == 0, f"generated evidence path is not ignored: {name}"


# ---------------------------------------------------------------------------
# Await / exclusion semantics for tag-build qualification
# ---------------------------------------------------------------------------


def _gate_aware_importer():
    from scripts import import_release_evidence as importer

    return importer


def test_required_checks_exclude_the_gate_itself():
    """The gate-keeper job name must never be required inside its own evidence."""
    importer = _gate_aware_importer()
    assert "Production Release Gate Audit" not in importer.REQUIRED_CHECKS
    assert "Dependency Review & Vulnerability Check" in importer.REQUIRED_CHECKS

    from zcoder.services.release_gate import _PROMOTION_REQUIREMENTS

    for required in _PROMOTION_REQUIREMENTS.values():
        assert "Production Release Gate Audit" not in required
    assert "Dependency Review & Vulnerability Check" in _PROMOTION_REQUIREMENTS["SECURITY"]


def test_release_tag_must_be_semver_and_match_source(monkeypatch):
    importer = _gate_aware_importer()
    monkeypatch.setattr(
        importer,
        "verify_version_integrity",
        lambda: {"version": "1.2.3", "pyproject": "1.2.3", "main": "1.2.3", "init": "1.2.3"},
    )

    assert importer.verify_release_tag("v1.2.3") == "1.2.3"
    for invalid in ("vgarbage", "v1", "v1.2.4", "1.2.3", "v1.2.3-rc.1", "v01.2.3"):
        with pytest.raises(importer.EvidenceImportError):
            importer.verify_release_tag(invalid)

    monkeypatch.setattr(
        importer,
        "verify_version_integrity",
        lambda: {
            "version": "1.2.3-rc.1+build.5",
            "pyproject": "1.2.3-rc.1+build.5",
            "main": "1.2.3-rc.1+build.5",
            "init": "1.2.3-rc.1+build.5",
        },
    )
    assert importer.verify_release_tag("v1.2.3-rc.1+build.5") == "1.2.3-rc.1+build.5"


def test_dependency_review_is_bound_to_the_merged_pull_request(monkeypatch):
    importer = _gate_aware_importer()
    candidate_sha = "a" * 40
    source_sha = "b" * 40
    responses = [
        json.dumps(
            [
                [
                    {
                        "merged_at": "2026-10-21T00:00:00Z",
                        "merge_commit_sha": candidate_sha,
                        "number": 42,
                        "head": {"sha": source_sha},
                        "base": {"sha": "c" * 40, "ref": "main"},
                        "html_url": "https://github.com/cvsz/zcoder/pull/42",
                    }
                ]
            ]
        ),
        json.dumps(
            [
                {
                    "check_runs": [
                        {
                            "name": "Dependency Review & Vulnerability Check",
                            "head_sha": source_sha,
                            "status": "completed",
                            "conclusion": "success",
                            "id": 42,
                            "html_url": "https://github.com/checks/42",
                        }
                    ]
                }
            ]
        ),
    ]

    def fake_run(command, **kwargs):
        assert command[0:2] == ["gh", "api"]
        return subprocess.CompletedProcess(command, 0, responses.pop(0), "")

    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    monkeypatch.setattr(importer, "_commit_tree", lambda repo, sha: "z" * 40)
    monkeypatch.setattr(importer, "_first_parent", lambda repo, sha: "c" * 40)
    monkeypatch.setattr(
        importer,
        "_verified_action_checks",
        lambda repo, sha, runs: [
            item
            | {
                "workflow_pull_requests": [
                    {"number": 42, "head": {"sha": source_sha}, "base": {"sha": "c" * 40, "ref": "main"}}
                ]
            }
            for item in runs
        ],
    )
    run = importer._dependency_review_for_merge("cvsz/zcoder", candidate_sha)
    assert run["head_sha"] == candidate_sha
    assert run["source_head_sha"] == source_sha
    assert run["conclusion"] == "success"
    assert run["pull_request_url"] == "https://github.com/cvsz/zcoder/pull/42"


def test_evaluate_check_runs_excludes_requested_checks():
    importer = _gate_aware_importer()
    excluded = {"docker-build"}
    runs = [
        {"name": name, "id": 1, "status": "completed", "conclusion": "success"}
        for name in importer.required_check_names(excluded)
    ]
    checks = importer.evaluate_check_runs(runs, excluded=excluded)
    assert "docker-build" not in checks
    assert set(checks) == set(importer.required_check_names(excluded))


def test_await_required_checks_polls_until_green(monkeypatch):
    importer = _gate_aware_importer()
    required = importer.REQUIRED_CHECKS

    def make_runs(state: str, conclusion: str | None):
        return [
            {
                "name": name,
                "id": 1,
                "status": state,
                "conclusion": conclusion,
            }
            for name in required
        ]

    # First poll: everything still running. Second poll: all green.
    polls = [make_runs("in_progress", None), make_runs("completed", "success")]
    monkeypatch.setattr(importer, "fetch_check_runs", lambda sha: polls.pop(0))

    importer.await_required_checks(
        "a" * 40, timeout_seconds=30.0, poll_seconds=0.001
    )  # must return without raising


def test_await_required_checks_fails_fast_on_failure(monkeypatch):
    importer = _gate_aware_importer()
    required = importer.REQUIRED_CHECKS

    failing = [
        {"name": name, "id": 1, "status": "completed", "conclusion": "success"} for name in required[1:]
    ]
    failing.append({"name": required[0], "id": 2, "status": "completed", "conclusion": "failure"})
    monkeypatch.setattr(importer, "fetch_check_runs", lambda sha: failing)

    with pytest.raises(importer.EvidenceImportError, match="failing hosted checks"):
        importer.await_required_checks("b" * 40, timeout_seconds=30.0, poll_seconds=0.001)


def test_await_required_checks_times_out_fail_closed(monkeypatch):
    importer = _gate_aware_importer()
    monkeypatch.setattr(importer, "fetch_check_runs", lambda sha: [])

    with pytest.raises(importer.EvidenceImportError, match="timed out"):
        importer.await_required_checks("c" * 40, timeout_seconds=0.0, poll_seconds=0.001)


def test_importer_rejects_requested_sha_other_than_checkout(monkeypatch):
    importer = _gate_aware_importer()
    monkeypatch.setattr(importer, "_run_git", lambda *args: "b" * 40 if args[1] == "--verify" else "a" * 40)
    monkeypatch.setattr(
        importer.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "", "")
    )
    with pytest.raises(importer.EvidenceImportError, match="does not match HEAD"):
        importer.resolve_candidate_sha("b" * 40)


def test_importer_fails_closed_when_status_unavailable(monkeypatch):
    importer = _gate_aware_importer()
    monkeypatch.setattr(importer, "_run_git", lambda *args: "a" * 40)
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, "", "status unavailable"),
    )
    with pytest.raises(importer.EvidenceImportError, match="working tree status"):
        importer.resolve_candidate_sha(None)


def test_pitr_requires_hosted_matrix_even_with_operational_evidence(evidence_dir, monkeypatch):
    sha = _head_sha()
    _write_evidence(
        evidence_dir / f"release-evidence-{sha[:8]}.json",
        _valid_evidence(sha, {"lint": _required_check("lint")}),
    )
    monkeypatch.setenv("ZCODER_PITR_EVIDENCE_JSON", json.dumps(_pitr_evidence(sha)))
    assert ProductionReleaseGate().gates["PITR"].verdict == GateVerdict.UNKNOWN


def test_final_requires_security_and_test_accounting(evidence_dir, monkeypatch):
    sha = _head_sha()
    names = set(release_gate_module._PROMOTION_REQUIREMENTS["FINAL"]) | {"lint", "test (3.12)", "test (3.13)"}
    checks = {name: _required_check(name) for name in names}
    _write_evidence(evidence_dir / f"release-evidence-{sha[:8]}.json", _valid_evidence(sha, checks))
    monkeypatch.setenv("ZCODER_PITR_EVIDENCE_JSON", json.dumps(_pitr_evidence(sha)))
    gate = ProductionReleaseGate()
    assert gate.gates["SECURITY"].verdict == GateVerdict.UNKNOWN
    assert gate.gates["FINAL"].verdict == GateVerdict.UNKNOWN


def _provider_check(repo, sha, job_id=42, run_id=123, app_id=15368):
    return {
        "name": "lint",
        "id": job_id,
        "head_sha": sha,
        "status": "completed",
        "conclusion": "success",
        "app": {"id": app_id, "slug": "github-actions"},
        "details_url": f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}",
        "check_suite": {"id": 456},
    }


def _provider_run(repo, sha, path=".github/workflows/ci.yml", run_id=123):
    return {
        "id": run_id,
        "workflow_id": 311917292,
        "path": path,
        "head_sha": sha,
        "repository": {"full_name": repo},
        "check_suite_id": 456,
        "run_number": 1,
        "run_attempt": 1,
        "event": "push",
    }


def test_same_name_check_from_unexpected_app_is_not_evidence(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40
    fake = _provider_check(repo, sha, app_id=987654)
    assert importer._verified_action_checks(repo, sha, [fake]) == []


def test_same_name_check_from_wrong_workflow_is_not_evidence(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40
    monkeypatch.setattr(
        importer, "_get_github_json", lambda path: _provider_run(repo, sha, ".github/workflows/unrelated.yml")
    )
    assert importer._verified_action_checks(repo, sha, [_provider_check(repo, sha)]) == []


def test_github_actions_name_without_actual_matching_job_is_not_evidence(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40

    def get(path):
        if path.endswith("/123"):
            return _provider_run(repo, sha)
        return {"jobs": []}

    monkeypatch.setattr(importer, "_get_github_json", get)
    assert importer._verified_action_checks(repo, sha, [_provider_check(repo, sha)]) == []


def test_verified_action_job_preserves_provider_state(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40

    def get(path):
        if path.endswith("/123"):
            return _provider_run(repo, sha)
        return {
            "jobs": [
                {
                    "id": 42,
                    "name": "lint",
                    "run_id": 123,
                    "run_attempt": 1,
                    "head_sha": sha,
                    "status": "in_progress",
                    "conclusion": None,
                    "check_run_url": f"https://api.github.com/repos/{repo}/check-runs/42",
                }
            ]
        }

    monkeypatch.setattr(importer, "_get_github_json", get)
    runs = importer._verified_action_checks(repo, sha, [_provider_check(repo, sha)])
    assert len(runs) == 1 and runs[0]["status"] == "in_progress"
    assert runs[0]["workflow_path"] == ".github/workflows/ci.yml"


def test_dependency_review_rejects_different_candidate_tree(monkeypatch):
    importer = _gate_aware_importer()
    candidate_sha, source_sha = "a" * 40, "b" * 40
    response = [
        [
            {
                "merged_at": "2026-10-21T00:00:00Z",
                "merge_commit_sha": candidate_sha,
                "number": 42,
                "head": {"sha": source_sha},
                "base": {"sha": "c" * 40, "ref": "main"},
                "html_url": "https://github.com/cvsz/zcoder/pull/42",
            }
        ]
    ]
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, json.dumps(response), ""),
    )
    monkeypatch.setattr(importer, "_commit_tree", lambda repo, sha: sha)
    with pytest.raises(importer.EvidenceImportError, match="tree"):
        importer._dependency_review_for_merge("cvsz/zcoder", candidate_sha)


def test_fetch_checks_filters_wrong_app_before_evaluation(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40
    candidates = [
        _provider_check(repo, sha, app_id=12345),
        _provider_check(repo, sha, app_id=12345) | {"name": "Dependency Review & Vulnerability Check"},
    ]
    monkeypatch.setenv("GITHUB_REPOSITORY", repo)
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, json.dumps([{"check_runs": candidates}]), ""
        ),
    )
    monkeypatch.setattr(
        importer,
        "_dependency_review_for_merge",
        lambda repo, sha: {"name": "Dependency Review & Vulnerability Check", "trusted": True},
    )
    checks = importer.fetch_check_runs(sha)
    assert all(item.get("trusted") is True for item in checks)


def test_latest_check_prefers_newer_provider_run_over_retry_of_old_run():
    importer = _gate_aware_importer()
    old = {
        "name": "lint",
        "id": 999,
        "run_number": 10,
        "run_attempt": 3,
        "status": "completed",
        "conclusion": "success",
    }
    new = {
        "name": "lint",
        "id": 100,
        "run_number": 11,
        "run_attempt": 1,
        "status": "in_progress",
        "conclusion": None,
    }
    assert importer._latest_by_name([new, old], ("lint",))["lint"] == new


def test_direct_dependency_check_must_not_bypass_merged_pr_context(monkeypatch):
    importer = _gate_aware_importer()
    repo, sha = "cvsz/zcoder", "a" * 40
    direct = {"name": "Dependency Review & Vulnerability Check", "head_sha": sha, "id": 42}
    monkeypatch.setenv("GITHUB_REPOSITORY", repo)
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, json.dumps([{"check_runs": [direct]}]), ""
        ),
    )
    monkeypatch.setattr(importer, "_verified_action_checks", lambda repo, sha, runs: runs)

    def no_merge(repo, sha):
        raise importer.EvidenceImportError("no merged PR")

    monkeypatch.setattr(importer, "_dependency_review_for_merge", no_merge)
    with pytest.raises(importer.EvidenceImportError, match="no merged PR"):
        importer.fetch_check_runs(sha)


@pytest.mark.parametrize(
    "pr_number,base_sha,base_ref",
    [
        (43, "c" * 40, "main"),
        (42, "d" * 40, "main"),
        (42, "c" * 40, "other"),
    ],
)
def test_dependency_same_head_wrong_pr_or_base_not_accepted(monkeypatch, pr_number, base_sha, base_ref):
    importer = _gate_aware_importer()
    repo, candidate, source, base = "cvsz/zcoder", "a" * 40, "b" * 40, "c" * 40
    pr = {
        "number": 42,
        "merged_at": "2026-10-21T00:00:00Z",
        "merge_commit_sha": candidate,
        "head": {"sha": source},
        "base": {"sha": base, "ref": "main"},
        "html_url": f"https://github.com/{repo}/pull/42",
    }
    check = {
        "name": "Dependency Review & Vulnerability Check",
        "head_sha": source,
        "id": 5,
        "workflow_pull_requests": [
            {"number": pr_number, "head": {"sha": source}, "base": {"sha": base_sha, "ref": base_ref}}
        ],
    }
    responses = iter([json.dumps([[pr]]), json.dumps([{"check_runs": [check]}])])
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, next(responses), ""),
    )
    monkeypatch.setattr(importer, "_commit_tree", lambda repo, sha: "e" * 40)
    monkeypatch.setattr(importer, "_first_parent", lambda repo, sha: base)
    monkeypatch.setattr(importer, "_verified_action_checks", lambda repo, sha, runs: runs)
    with pytest.raises(importer.EvidenceImportError, match="no verified dependency review"):
        importer._dependency_review_for_merge(repo, candidate)


@pytest.mark.parametrize(
    "fault",
    [None, "wrong-pr", "wrong-parent", "wrong-tree", "workflow-changed", "outside-step", "missing-checkout"],
)
def test_historical_dependency_evidence_requires_pinned_workflow_and_exact_checkout(monkeypatch, fault):
    importer = _gate_aware_importer()
    repo, source, base, tree, merge = "cvsz/zcoder", "b" * 40, "c" * 40, "d" * 40, "e" * 40

    def gh(path):
        if "/contents/" in path:
            return {"sha": "f" * 40 if fault == "workflow-changed" else importer._DEPENDENCY_WORKFLOW_BLOB}
        return {
            "sha": merge,
            "tree": {"sha": "f" * 40 if fault == "wrong-tree" else tree},
            "parents": [{"sha": "f" * 40 if fault == "wrong-parent" else base}, {"sha": source}],
        }

    monkeypatch.setattr(importer, "_get_github_json", gh)
    ref = 43 if fault == "wrong-pr" else 42
    stamp = "2026-10-21T00:00:05.123Z" if fault == "outside-step" else "2026-10-21T00:00:02.123Z"
    lines = [
        "2026-10-21T00:00:01.123Z " + importer._CHECKOUT_GROUP,
        stamp
        + f" [command]/usr/bin/git -c protocol.version=2 fetch --no-tags --prune --no-recurse-submodules --depth=1 origin +{merge}:refs/remotes/pull/{ref}/merge",
        "2026-10-21T00:00:02.234Z "
        + (
            "other command"
            if fault == "missing-checkout"
            else f"[command]/usr/bin/git checkout --progress --force refs/remotes/pull/{ref}/merge"
        ),
        f"2026-10-21T00:00:02.345Z HEAD is now at {merge[:7]} Merge {source} into {base}",
        "2026-10-21T00:00:03.123Z " + importer._DEPENDENCY_GROUP,
    ]
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "\n".join(lines), ""),
    )
    run = {
        "id": 42,
        "status": "completed",
        "workflow_pull_requests": [],
        "workflow_job_steps": [
            {
                "name": "Checkout repository",
                "number": 2,
                "conclusion": "success",
                "started_at": "2026-10-21T00:00:01Z",
                "completed_at": "2026-10-21T00:00:02Z",
            },
            {"name": "Dependency Review", "number": 3},
        ],
    }
    result = importer._dependency_context(repo, source, base, tree, 42, run)
    if fault:
        assert result is None
    else:
        assert result == {"dependency_context": "verified-pinned-checkout", "checked_merge_sha": merge}
