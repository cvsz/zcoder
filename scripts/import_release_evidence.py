#!/usr/bin/env python3
"""Import hosted CI evidence for the current release-candidate commit.

The production release gate refuses to report a fully qualified release
until hosted validation evidence is bound to the exact candidate commit.
This importer collects that evidence:

1. Verifies version integrity across pyproject.toml, src/zcoder/main.py,
   and src/zcoder/__init__.py.
2. Fetches GitHub check runs for the exact HEAD SHA and requires every
   release-relevant check to be completed with a successful conclusion.
3. Writes a JSON evidence record under ``docs/evidence/`` bound to the
   candidate SHA. The record is not signed; the authority is the trusted
   workflow's fresh GitHub API read, not a standalone JSON file.

Usage:
    python scripts/import_release_evidence.py            # current HEAD
    python scripts/import_release_evidence.py --sha <sha>
    python scripts/import_release_evidence.py --await    # tag builds: wait for
        the concurrent hosted suite on this SHA to finish green, then import

Exit codes: 0 = evidence imported, 1 = evidence missing or not qualified.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess  # nosec B404  # fixed git/gh invocations, never a shell
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
GIT_BIN = shutil.which("git") or "git"
EVIDENCE_DIR = REPO_ROOT / "docs" / "evidence"
EVIDENCE_SCHEMA_VERSION = 1

# Hosted checks that must pass before a release candidate is qualified.
# Keep in sync with .github/workflows/*. "Production Release Gate Audit" is
# intentionally not listed: it is the gate-keeper itself on tag builds and
# cannot be required inside the evidence it produces.
REQUIRED_CHECKS: tuple[str, ...] = (
    "lint",
    "security",
    "test (3.12)",
    "test (3.13)",
    "docker-build",
    "Analyze Python Code Security",
    "Bandit and pip-audit",
    "Dependency Review & Vulnerability Check",
    "Gitleaks secret scan",
    "actionlint workflows",
    "Helm v3.21.3 Lint & Template Check",
    "Package Helm Chart & Checksums",
    "Validate TypeScript SDK & Types",
    "lock-check",
    "sync-locked",
)


# GitHub Actions emits the check records, but their names alone are not
# authority. Bind each release-relevant name to its canonical workflow path.
_ACTIONS_APP_ID = 15368
# A closed PR's provider run can lose its pull_requests association. Only
# this reviewed, two-step pinned workflow can use the historical checkout
# proof fallback; a changed workflow requires fresh provider PR metadata.
_DEPENDENCY_WORKFLOW_BLOB = "92f82848aaec100004c9cff6b8e929a780ac54bf"
_CHECKOUT_GROUP = "##[group]Run actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
_DEPENDENCY_GROUP = "##[group]Run actions/dependency-review-action@bbc44d14a204704ccc493733616cd1e93a0321ec"

_EXPECTED_WORKFLOW_PATHS = {
    "lint": ".github/workflows/ci.yml",
    "security": ".github/workflows/ci.yml",
    "test (3.12)": ".github/workflows/ci.yml",
    "test (3.13)": ".github/workflows/ci.yml",
    "docker-build": ".github/workflows/ci.yml",
    "Analyze Python Code Security": ".github/workflows/codeql.yml",
    "Bandit and pip-audit": ".github/workflows/security-scan.yml",
    "Dependency Review & Vulnerability Check": ".github/workflows/dependency-review.yml",
    "Gitleaks secret scan": ".github/workflows/security-scan.yml",
    "actionlint workflows": ".github/workflows/security-scan.yml",
    "Helm v3.21.3 Lint & Template Check": ".github/workflows/helm-lint.yml",
    "Package Helm Chart & Checksums": ".github/workflows/helm-lint.yml",
    "Validate TypeScript SDK & Types": ".github/workflows/sdk-check.yml",
    "lock-check": ".github/workflows/reproducibility.yml",
    "sync-locked": ".github/workflows/reproducibility.yml",
}


class EvidenceImportError(Exception):
    """Raised when release evidence cannot be imported (fail-closed)."""


def _run_git(*args: str) -> str:
    result = subprocess.run(  # nosec B603  # resolved git argv, no shell
        [GIT_BIN, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise EvidenceImportError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def resolve_candidate_sha(requested: str | None) -> str:
    """Resolve the release-candidate commit and require a clean checkout."""
    if requested:
        sha = _run_git("rev-parse", "--verify", f"{requested}^{{commit}}")
    else:
        sha = _run_git("rev-parse", "--verify", "HEAD")
    head = _run_git("rev-parse", "HEAD")
    if sha != head:
        raise EvidenceImportError("candidate SHA does not match HEAD")
    dirty = subprocess.run(  # nosec B603  # resolved git argv, no shell
        [GIT_BIN, "status", "--porcelain"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if dirty.returncode != 0:
        raise EvidenceImportError("working tree status unavailable")
    if dirty.stdout.strip():
        raise EvidenceImportError("working tree is dirty — commit or stash before importing evidence")
    return sha


def verify_version_integrity() -> dict[str, str]:
    """Verify runtime version exports derive from the project distribution metadata."""
    try:
        project_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        version_value = project_data["project"]["version"]
        main_source = (REPO_ROOT / "src" / "zcoder" / "main.py").read_text(encoding="utf-8")
        init_source = (REPO_ROOT / "src" / "zcoder" / "__init__.py").read_text(encoding="utf-8")
    except (KeyError, OSError, tomllib.TOMLDecodeError) as exc:
        raise EvidenceImportError(f"version mismatch: canonical project metadata is invalid ({exc})") from exc

    if not isinstance(version_value, str) or not version_value.strip():
        raise EvidenceImportError("version mismatch: project.version must be a non-empty string")

    modules = {
        "main.VERSION": (main_source, "VERSION"),
        "zcoder.__version__": (init_source, "__version__"),
    }
    invalid = [
        export for export, (source, name) in modules.items() if not _uses_distribution_version(source, name)
    ]
    if invalid:
        raise EvidenceImportError(
            f'version mismatch: {", ".join(invalid)} must derive from importlib.metadata.version("zcoder")'
        )

    return {
        "pyproject": version_value,
        "main": version_value,
        "init": version_value,
        "version": version_value,
    }


def _uses_distribution_version(source: str, export_name: str) -> bool:
    """Return whether an exported version is read from this distribution's metadata."""
    try:
        module = ast.parse(source)
    except SyntaxError:
        return False

    version_names = {
        alias.asname or alias.name
        for node in ast.walk(module)
        if isinstance(node, ast.ImportFrom) and node.module == "importlib.metadata"
        for alias in node.names
        if alias.name == "version"
    }
    for node in ast.walk(module):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(isinstance(target, ast.Name) and target.id == export_name for target in targets):
            continue
        value = node.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in version_names
            and len(value.args) == 1
            and isinstance(value.args[0], ast.Constant)
            and value.args[0].value == "zcoder"
            and not value.keywords
        ):
            return True
    return False


def verify_release_tag(tag: str) -> str:
    """Require a valid SemVer tag whose version matches the checked-out source."""
    semver = (
        r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
        r"(?:-(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
        r"(?:\.(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*)?"
        r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    )
    if not re.fullmatch(semver, tag):
        raise EvidenceImportError(f"invalid release tag: {tag}")
    version = verify_version_integrity()["version"]
    if tag != f"v{version}":
        raise EvidenceImportError(f"release tag {tag} does not match source version v{version}")
    return version


def _get_github_json(path: str) -> dict[str, Any]:
    result = subprocess.run(  # nosec B603 B607
        ["gh", "api", path], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise EvidenceImportError("GitHub provenance evidence unavailable")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise EvidenceImportError("invalid GitHub provenance evidence") from exc
    if not isinstance(data, dict):
        raise EvidenceImportError("invalid GitHub provenance evidence")
    return data


def _commit_tree(repo: str, sha: str) -> str:
    record = _get_github_json(f"repos/{repo}/git/commits/{sha}")
    tree = record.get("tree")
    if record.get("sha") != sha or not isinstance(tree, dict):
        raise EvidenceImportError("commit tree evidence not bound to candidate")
    tree_sha = tree.get("sha")
    if not isinstance(tree_sha, str) or not re.fullmatch(r"[a-f0-9]{40}", tree_sha):
        raise EvidenceImportError("invalid commit tree identity")
    return tree_sha


def _first_parent(repo: str, sha: str) -> str:
    record = _get_github_json(f"repos/{repo}/git/commits/{sha}")
    parents = record.get("parents")
    if record.get("sha") != sha or not isinstance(parents, list) or not parents:
        raise EvidenceImportError("candidate first-parent evidence unavailable")
    parent = parents[0].get("sha")
    if not isinstance(parent, str) or not re.fullmatch(r"[a-f0-9]{40}", parent):
        raise EvidenceImportError("invalid candidate first-parent identity")
    return parent


def _historical_checkout_proof(
    repo: str, source: str, base: str, tree: str, number: int, run: dict[str, Any]
) -> str | None:
    """Recover deleted PR association only for the verified pinned workflow."""
    if run.get("status") != "completed":
        return None
    for sha in (source, base):
        response = _get_github_json(
            f"repos/{repo}/contents/.github/workflows/dependency-review.yml?ref={sha}"
        )
        if response.get("sha") != _DEPENDENCY_WORKFLOW_BLOB:
            return None
    job_id = run.get("id")
    if not isinstance(job_id, int):
        return None
    # The verified job steps come from the provider, not from local JSON.
    steps = run.get("workflow_job_steps") or []
    checkout = [step for step in steps if step.get("name") == "Checkout repository"]
    dependency = [step for step in steps if step.get("name") == "Dependency Review"]
    if len(checkout) != 1 or len(dependency) != 1:
        return None
    first, second = checkout[0], dependency[0]
    if first.get("conclusion") != "success" or first.get("number") != 2 or second.get("number") != 3:
        return None
    start, finish = first.get("started_at"), first.get("completed_at")
    if not isinstance(start, str) or not isinstance(finish, str):
        return None
    logs = subprocess.run(  # nosec B603 B607
        ["gh", "api", f"repos/{repo}/actions/jobs/{job_id}/logs"], capture_output=True, text=True, check=False
    )
    if logs.returncode != 0:
        return None
    lines = [line.split(" ", 1) for line in logs.stdout.splitlines() if " " in line]
    groups = [i for i, (_, message) in enumerate(lines) if message == _CHECKOUT_GROUP]
    ends = [i for i, (_, message) in enumerate(lines) if message == _DEPENDENCY_GROUP]
    if len(groups) != 1 or len(ends) != 1 or groups[0] >= ends[0]:
        return None
    # The checkout group's provider step has second-resolution boundaries.
    section = [
        message for time, message in lines[groups[0] : ends[0]] if start[:19] <= time[:19] <= finish[:19]
    ]
    fetch = re.compile(
        r"\[command\]/usr/bin/git -c protocol.version=2 fetch --no-tags --prune "
        r"--no-recurse-submodules --depth=1 origin \+([a-f0-9]{40}):refs/remotes/pull/([1-9][0-9]*)/merge"
    )
    matches = [(index, match) for index, line in enumerate(section) if (match := fetch.fullmatch(line))]
    if len(matches) != 1 or int(matches[0][1].group(2)) != number:
        return None
    index, match = matches[0]
    merge = match.group(1)
    head_line = re.compile(rf"HEAD is now at ([a-f0-9]{{7,40}}) Merge {source} into {base}")
    head_matches = [item for line in section[index + 1 :] if (item := head_line.fullmatch(line))]
    checkout_command = f"[command]/usr/bin/git checkout --progress --force refs/remotes/pull/{number}/merge"
    if (
        len(head_matches) != 1
        or not merge.startswith(head_matches[0].group(1))
        or section[index + 1 :].count(checkout_command) != 1
    ):
        return None
    # The log does not establish commit content. Read immutable provider
    # commit tree and both parents to bind the checkout to the actual merge.
    record = _get_github_json(f"repos/{repo}/git/commits/{merge}")
    if (
        record.get("sha") != merge
        or (record.get("tree") or {}).get("sha") != tree
        or [parent.get("sha") for parent in record.get("parents", [])] != [base, source]
    ):
        return None
    return merge


def _dependency_context(
    repo: str, source: str, base: str, tree: str, number: int, run: dict[str, Any]
) -> dict[str, Any] | None:
    prs = run.get("workflow_pull_requests")
    if not isinstance(prs, list):
        return None
    if prs:
        if len(prs) != 1:
            return None
        pr = prs[0]
        if (
            pr.get("number") != number
            or (pr.get("head") or {}).get("sha") != source
            or (pr.get("base") or {}).get("sha") != base
            or (pr.get("base") or {}).get("ref") != "main"
        ):
            return None
        return {"dependency_context": "provider-pr-metadata"}
    merge = _historical_checkout_proof(repo, source, base, tree, number, run)
    return {"dependency_context": "verified-pinned-checkout", "checked_merge_sha": merge} if merge else None


def _verified_action_checks(repo: str, sha: str, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Authenticate check identity against GitHub Actions run and actual job."""
    verified: list[dict[str, Any]] = []
    run_cache: dict[int, dict[str, Any]] = {}
    jobs_cache: dict[int, list[dict[str, Any]]] = {}
    prefix = f"https://github.com/{repo}/actions/runs/"
    for check in runs:
        name = check.get("name")
        expected_path = _EXPECTED_WORKFLOW_PATHS.get(name, "")
        app = check.get("app") or {}
        if not expected_path or app.get("id") != _ACTIONS_APP_ID or app.get("slug") != "github-actions":
            continue
        detail = check.get("details_url") or ""
        match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]*)/job/([1-9][0-9]*)", detail)
        if not match or check.get("head_sha") != sha:
            continue
        run_id, job_id = map(int, match.groups())
        if check.get("id") != job_id:
            continue
        if run_id not in run_cache:
            run_cache[run_id] = _get_github_json(f"repos/{repo}/actions/runs/{run_id}")
        run = run_cache[run_id]
        event = "pull_request" if name == "Dependency Review & Vulnerability Check" else "push"
        if (
            run.get("id") != run_id
            or run.get("path") != expected_path
            or (run.get("repository") or {}).get("full_name") != repo
            or run.get("head_sha") != sha
            or run.get("event") != event
            or run.get("check_suite_id") != (check.get("check_suite") or {}).get("id")
            or not isinstance(run.get("workflow_id"), int)
            or not isinstance(run.get("run_number"), int)
        ):
            continue
        if run_id not in jobs_cache:
            payload = _get_github_json(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
            jobs = payload.get("jobs")
            if not isinstance(jobs, list) or payload.get("total_count", len(jobs)) > len(jobs):
                raise EvidenceImportError("incomplete workflow job evidence")
            jobs_cache[run_id] = jobs
        job = next((item for item in jobs_cache[run_id] if item.get("id") == job_id), None)
        if (
            job is None
            or job.get("name") != name
            or job.get("run_id") != run_id
            or job.get("head_sha") != sha
            or job.get("check_run_url") != f"https://api.github.com/repos/{repo}/check-runs/{job_id}"
            or not isinstance(job.get("run_attempt"), int)
        ):
            continue
        verified.append(
            {
                **check,
                "status": job.get("status"),
                "conclusion": job.get("conclusion"),
                "workflow_id": run["workflow_id"],
                "workflow_path": expected_path,
                "run_number": run["run_number"],
                "run_attempt": job["run_attempt"],
                "run_id": run_id,
                "workflow_pull_requests": run.get("pull_requests"),
                "workflow_job_steps": job.get("steps"),
            }
        )
    return verified


def fetch_check_runs(sha: str) -> list[dict[str, Any]]:
    """Fetch completed GitHub check runs bound to the candidate SHA."""
    repo = os.environ.get("GITHUB_REPOSITORY") or _repo_slug()
    result = subprocess.run(  # nosec B603 B607  # fixed argv, gh resolved from PATH, no shell
        [
            "gh",
            "api",
            f"repos/{repo}/commits/{sha}/check-runs?filter=all&per_page=100",
            "--paginate",
            "--slurp",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise EvidenceImportError(
            f"GitHub check-run evidence unavailable: {(result.stderr or result.stdout).strip()[:300]}"
        )
    try:
        pages = json.loads(result.stdout)
        if not isinstance(pages, list):
            raise ValueError("evidence is not a list of pages")
        runs = [run for page in pages for run in page.get("check_runs", [])]
    except (json.JSONDecodeError, AttributeError) as exc:
        raise EvidenceImportError(f"invalid check-run evidence payload: {exc}") from exc
    for run in runs:
        if not run.get("name") or run.get("head_sha") != sha:
            raise EvidenceImportError("check-run evidence not bound to candidate SHA")
    # A PR check on this SHA is not itself a proof about this merged
    # candidate; always bind dependency evidence to its actual merged PR.
    runs = _verified_action_checks(
        repo, sha, [run for run in runs if run.get("name") != "Dependency Review & Vulnerability Check"]
    )
    runs.append(_dependency_review_for_merge(repo, sha))
    return runs


def _dependency_review_for_merge(repo: str, sha: str) -> dict[str, Any]:
    """Bind the PR-only dependency review to the exact squash merge commit."""
    pulls = subprocess.run(  # nosec B603 B607  # fixed argv, gh resolved from PATH, no shell
        ["gh", "api", f"repos/{repo}/commits/{sha}/pulls", "--paginate", "--slurp"],
        capture_output=True,
        text=True,
        check=False,
    )
    if pulls.returncode != 0:
        raise EvidenceImportError(
            f"merged pull-request evidence unavailable: {(pulls.stderr or pulls.stdout).strip()[:300]}"
        )
    try:
        pages = json.loads(pulls.stdout)
        candidates = [pull for page in pages for pull in page]
        merged = [
            pull for pull in candidates if pull.get("merged_at") and pull.get("merge_commit_sha") == sha
        ]
        if len(merged) != 1:
            raise ValueError("candidate SHA does not identify exactly one merged pull request")
        pull = merged[0]
        source_sha = pull["head"]["sha"]
        pull_url = pull["html_url"]
        number = pull["number"]
        pr_base_sha = pull["base"]["sha"]
        if (
            not isinstance(number, int)
            or number <= 0
            or pull["base"]["ref"] != "main"
            or not isinstance(source_sha, str)
            or not re.fullmatch(r"[a-f0-9]{40}", source_sha)
        ):
            raise ValueError("candidate does not identify a merged main PR")
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise EvidenceImportError(f"invalid merged pull-request evidence: {exc}") from exc

    candidate_tree = _commit_tree(repo, sha)
    if _commit_tree(repo, source_sha) != candidate_tree:
        raise EvidenceImportError("merged pull-request source tree does not match candidate tree")

    base = _first_parent(repo, sha)
    if pr_base_sha != base:
        raise EvidenceImportError("merged pull request base does not match candidate first parent")
    checks = subprocess.run(  # nosec B603 B607  # fixed argv, gh resolved from PATH, no shell
        [
            "gh",
            "api",
            f"repos/{repo}/commits/{source_sha}/check-runs?filter=all&per_page=100",
            "--paginate",
            "--slurp",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if checks.returncode != 0:
        raise EvidenceImportError(
            f"pull-request dependency review unavailable: {(checks.stderr or checks.stdout).strip()[:300]}"
        )
    try:
        pages = json.loads(checks.stdout)
        runs = [run for page in pages for run in page.get("check_runs", [])]
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise EvidenceImportError(f"invalid pull-request check evidence: {exc}") from exc
    runs = _verified_action_checks(repo, source_sha, runs)
    review_runs = [
        run
        for run in runs
        if run.get("name") == "Dependency Review & Vulnerability Check" and run.get("head_sha") == source_sha
    ]
    bound_runs = []
    for run in review_runs:
        context = _dependency_context(repo, source_sha, base, candidate_tree, number, run)
        if context is not None:
            bound_runs.append(run | context)
    if not bound_runs:
        raise EvidenceImportError(
            f"merged pull request {pull_url} has no verified dependency review on head {source_sha}"
        )
    run = max(bound_runs, key=_check_order)
    return {
        **run,
        "head_sha": sha,
        "pull_request_url": pull_url,
        "source_head_sha": source_sha,
        "candidate_tree_sha": candidate_tree,
        "dependency_base_sha": base,
        "dependency_pr_number": number,
    }


def _repo_slug() -> str:
    url = _run_git("remote", "get-url", "origin")
    match = re.search(r"github\.com[:/](?P<slug>.+?)(?:\.git)?$", url)
    if not match:
        raise EvidenceImportError("cannot derive repository slug from origin URL")
    return match.group("slug")


def required_check_names(excluded: frozenset[str] | set[str]) -> tuple[str, ...]:
    """Effective required set after caller-requested exclusions."""
    return tuple(name for name in REQUIRED_CHECKS if name not in excluded)


def evaluate_check_runs(
    runs: list[dict[str, Any]],
    excluded: frozenset[str] | set[str] = frozenset(),
) -> dict[str, dict[str, str]]:
    """Pick the most authoritative completed run per required check name."""
    required = required_check_names(excluded)
    latest = _latest_by_name(runs, required)

    missing = [name for name in required if name not in latest]
    failing: list[tuple[str, str]] = []
    for name in required:
        run = latest.get(name)
        if run is None:
            continue
        status = run.get("status")
        conclusion = run.get("conclusion")
        if status != "completed":
            failing.append((name, f"status={status}"))
        elif conclusion != "success":
            failing.append((name, f"conclusion={conclusion}"))

    if missing:
        raise EvidenceImportError(f"missing hosted checks: {', '.join(missing)}")
    if failing:
        detail = ", ".join(f"{name} ({reason})" for name, reason in failing)
        raise EvidenceImportError(f"failing hosted checks: {detail}")

    result: dict[str, dict[str, str]] = {}
    for name in required:
        run = latest[name]
        result[name] = {
            "id": str(run.get("id")),
            "conclusion": run.get("conclusion") or "",
            "html_url": run.get("html_url") or "",
        }
        for field in (
            "source_head_sha",
            "pull_request_url",
            "candidate_tree_sha",
            "dependency_base_sha",
            "dependency_pr_number",
            "dependency_context",
            "checked_merge_sha",
            "workflow_id",
            "workflow_path",
            "run_id",
            "run_number",
            "run_attempt",
        ):
            if run.get(field):
                result[name][field] = str(run[field])
    return result


def await_required_checks(
    sha: str,
    excluded: frozenset[str] | set[str] = frozenset(),
    timeout_seconds: float = 1800.0,
    poll_seconds: float = 60.0,
) -> None:
    """Block until every required hosted check on the candidate SHA is green.

    Used inside a tag build where this very qualification starts concurrent
    check runs bound to the same SHA. Any check that completes with a
    non-success conclusion aborts immediately; the loop fails closed when the
    deadline expires. Transient evidence-fetch failures are tolerated up to a
    short consecutive-error budget before giving up.
    """
    required = required_check_names(excluded)
    deadline = time.monotonic() + timeout_seconds
    consecutive_errors = 0
    while True:
        try:
            latest = _latest_by_name(fetch_check_runs(sha), required)
            consecutive_errors = 0
        except EvidenceImportError as exc:
            consecutive_errors += 1
            if consecutive_errors > 5:
                raise EvidenceImportError(
                    f"evidence unavailable from GitHub after repeated attempts: {exc}"
                ) from exc
            latest = {}

        missing = [name for name in required if name not in latest]
        pending = [name for name in required if name in latest and latest[name].get("status") != "completed"]
        failed = [
            (name, latest[name].get("conclusion"))
            for name in required
            if name in latest
            and latest[name].get("status") == "completed"
            and latest[name].get("conclusion") != "success"
        ]
        if failed:
            detail = ", ".join(f"{name} (conclusion={conclusion})" for name, conclusion in failed)
            raise EvidenceImportError(f"failing hosted checks: {detail}")
        if not missing and not pending:
            return
        if time.monotonic() > deadline:
            waiting = ", ".join([*missing, *pending])
            raise EvidenceImportError(
                f"timed out after {timeout_seconds / 60:.0f} min waiting for hosted checks: {waiting}"
            )
        time.sleep(poll_seconds)


def _check_order(run: dict[str, Any]) -> tuple[int, int, int]:
    return (int(run.get("run_number", 0)), int(run.get("run_attempt", 0)), int(run.get("id", 0)))


def _latest_by_name(runs: list[dict[str, Any]], required: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """Fold the check-run list down to the newest run per required name."""
    latest: dict[str, dict[str, Any]] = {}
    for run in runs:
        name = run.get("name") or ""
        if name not in required:
            continue
        current = latest.get(name)
        if current is None or _check_order(run) > _check_order(current):
            latest[name] = run
    return latest


def build_evidence(sha: str, checks: dict[str, dict[str, str]]) -> dict[str, Any]:
    versions = verify_version_integrity()
    return {
        "schema": EVIDENCE_SCHEMA_VERSION,
        "imported_at": time.time(),
        "sha": sha,
        "version": versions["version"],
        "version_sources": versions,
        "checks": checks,
    }


def write_evidence(evidence: dict[str, Any], out_path: Path | None) -> Path:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    target = out_path or (EVIDENCE_DIR / f"release-evidence-{evidence['sha'][:8]}.json")
    target.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", help="candidate commit SHA (defaults to HEAD)")
    parser.add_argument("--release-tag", help="validate a SemVer tag against the source version")
    parser.add_argument("--out", type=Path, help="write evidence to an explicit path")
    parser.add_argument(
        "--print", action="store_true", help="print the evidence record instead of writing it"
    )
    parser.add_argument(
        "--await",
        dest="await_checks",
        action="store_true",
        help="wait until hosted checks on the candidate SHA are green before importing "
        "(for tag builds that trigger the suite concurrently)",
    )
    parser.add_argument(
        "--exclude-check",
        action="append",
        default=[],
        metavar="NAME",
        help="skip a hosted check name from the required set (repeatable)",
    )
    parser.add_argument(
        "--timeout-minutes",
        type=float,
        default=30.0,
        help="deadline for --await (default: 30)",
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=60.0,
        help="interval between evidence polls with --await (default: 20)",
    )
    args = parser.parse_args(argv)

    excluded = frozenset(args.exclude_check)
    unknown_exclusions = sorted(set(excluded) - set(REQUIRED_CHECKS))
    if unknown_exclusions:
        print(
            f"NOT QUALIFIED: --exclude-check names not in the required set: {', '.join(unknown_exclusions)}",
            file=sys.stderr,
        )
        return 1

    try:
        if args.release_tag:
            verify_release_tag(args.release_tag)
        sha = resolve_candidate_sha(args.sha)
        if args.await_checks:
            await_required_checks(
                sha,
                excluded=excluded,
                timeout_seconds=args.timeout_minutes * 60.0,
                poll_seconds=args.poll_seconds,
            )
        runs = fetch_check_runs(sha)
        checks = evaluate_check_runs(runs, excluded=excluded)
        evidence = build_evidence(sha, checks)
    except EvidenceImportError as exc:
        print(f"NOT QUALIFIED: {exc}", file=sys.stderr)
        return 1

    if args.print:
        print(json.dumps(evidence, indent=2))
        return 0

    target = write_evidence(evidence, args.out)
    print(f"EVIDENCE IMPORTED: {target}")
    print(f"candidate {evidence['sha']} version {evidence['version']}: {len(checks)} hosted checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
