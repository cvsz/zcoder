"""Ensure automated PR inspection cannot impersonate an independent reviewer."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_FILES = (
    "auto-fix-open-prs.yml",
    "automated-audit-review-approve.yml",
)


@pytest.mark.parametrize("filename", WORKFLOW_FILES)
def test_pr_audit_workflow_is_read_only_and_has_no_privileged_secret(filename):
    source = (ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8")
    document = yaml.safe_load(source)
    assert document["permissions"] == {"contents": "read", "pull-requests": "read"}
    triggers = document.get("on", document.get(True))  # PyYAML YAML 1.1 interprets on as bool.
    assert "pull_request_target" not in triggers
    assert "secrets." not in source
    assert "--approve" not in source
    assert "gh pr merge" not in source
    assert "--request-changes" not in source
    for job in document["jobs"].values():
        assert all(level == "read" for level in job.get("permissions", {}).values())
        assert job["timeout-minutes"] <= 15
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
            assert "post-review-comment.sh" not in str(step.get("run", ""))


def test_exact_pr_audit_checks_out_resolved_head_without_running_pr_scripts():
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "automated-audit-review-approve.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["audit"]["steps"]
    resolve, checkout, inspect, outcome = steps
    assert resolve["id"] == "resolve"
    assert "HEAD_SHA" in resolve["run"]
    assert checkout["with"]["ref"] == "${{ steps.resolve.outputs.sha }}"
    assert inspect["env"]["EXPECTED_SHA"] == checkout["with"]["ref"]
    assert "git rev-parse HEAD" in inspect["run"]
    assert 'git", "ls-files' in inspect["run"]
    assert outcome["if"] == "always()"
    assert "GITHUB_STEP_SUMMARY" in outcome["run"]
