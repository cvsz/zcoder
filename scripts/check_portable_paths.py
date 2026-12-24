#!/usr/bin/env python3
"""Reject tracked paths that cannot be checked out safely on Windows."""

from __future__ import annotations

import subprocess  # nosec B404 - fixed argv, no shell
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
}
FORBIDDEN = set('<>:"\\|?*')


def portability_issues(paths: list[str]) -> list[str]:
    """Report invalid components and collisions, including directory aliases."""
    issues: set[str] = set()
    folded_prefixes: dict[str, str] = {}
    for path in paths:
        components = path.split("/")
        for index, component in enumerate(components):
            prefix = "/".join(components[: index + 1])
            folded = prefix.casefold()
            previous = folded_prefixes.setdefault(folded, prefix)
            if previous != prefix:
                issues.add(f"case-insensitive collision: {previous!r} and {prefix!r}")
            stem = component.split(".", 1)[0].rstrip(" ").upper()
            if stem in RESERVED:
                issues.add(f"Windows reserved name: {prefix!r}")
            if component.endswith((" ", ".")) or any(
                char in FORBIDDEN or ord(char) < 32 for char in component
            ):
                issues.add(f"Windows-invalid path component: {prefix!r}")
    return sorted(issues)


def main() -> int:
    data = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)  # nosec B603 B607
    paths = [name.decode("utf-8", errors="surrogateescape") for name in data.split(b"\0") if name]
    if not paths:
        print("No tracked paths found; checkout portability was not verified.")
        return 1
    issues = portability_issues(paths)
    if issues:
        for issue in issues:
            print(issue)
        return 1
    print(f"{len(paths)} tracked paths passed the Windows component and case-collision check.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
