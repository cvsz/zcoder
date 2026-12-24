"""Regression tests for portable repository path checks."""

from scripts.check_portable_paths import portability_issues


def test_normal_paths_pass():
    assert portability_issues(["src/zcoder/main.py", "docs/audit/summary.md", "config/COM10.toml"]) == []


def test_case_collisions_include_directories():
    issues = portability_issues(["docs/FAQ.md", "docs/faq.md", "Dir/a.txt", "dir/b.txt"])
    assert any("FAQ.md" in issue and "faq.md" in issue for issue in issues)
    assert any("'Dir'" in issue and "'dir'" in issue for issue in issues)


def test_reserved_and_invalid_windows_components():
    issues = portability_issues(["nul", "docs/COM1.txt", "LPT²", "dir/trailing.", "dir/space ", "a:stream"])
    assert len(issues) == 6
    assert sum("Windows reserved name" in issue for issue in issues) == 3
