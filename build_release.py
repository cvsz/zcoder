#!/usr/bin/env python3
"""Cross-platform build and release script for ZCoder."""

import datetime
import json
import platform
import subprocess
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
SRC_DIR = REPO_DIR / "src/zcoder"
DIST_DIR = REPO_DIR / "dist"
BUILD_DIR = REPO_DIR / "build"


def get_platform() -> str:
    """Return normalized platform name."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    if system == "windows":
        return "windows"
    elif system == "darwin":
        return "macos"
    elif system == "linux":
        if "arm" in machine:
            return "linux_arm"
        return "linux"
    return "unknown"


def is_windows() -> bool:
    return get_platform() == "windows"


def is_macos() -> bool:
    return get_platform() == "macos"


def is_linux() -> bool:
    return get_platform().startswith("linux")


def run_cmd(cmd: list, cwd: Path = REPO_DIR) -> tuple:
    """Run a command and return (success, output)."""
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=300,
        )
        return result.returncode == 0, result.stdout + result.stderr
    except subprocess.TimeoutExpired as e:
        return False, f"Command timed out: {e}"
    except Exception as e:
        return False, str(e)


def check_python() -> bool:
    """Check if Python 3.12+ is available."""
    version = sys.version_info
    return version.major == 3 and version.minor >= 12


def build_wheel() -> bool:
    """Build Python wheel distribution."""
    print("Building Python wheel...")

    if not check_python():
        print("Python 3.12+ required")
        return False

    # Install build tools
    success, _ = run_cmd([sys.executable, "-m", "pip", "install", "build", "wheel"])
    if not success:
        print("Failed to install build tools")
        return False

    # Clean previous dist
    if DIST_DIR.exists():
        for f in DIST_DIR.iterdir():
            if f.is_file():
                f.unlink()

    # Build wheel
    success, output = run_cmd(
        [
            sys.executable,
            "-m",
            "build",
            "--wheel",
            "--outdir",
            str(DIST_DIR),
        ]
    )

    if success:
        print("Wheel build successful")
        # List wheel files
        wheel_files = list(DIST_DIR.glob("*.whl"))
        for f in wheel_files:
            print(f"   {f.name} ({f.stat().st_size // 1024} KB)")
    else:
        print("Wheel build failed")
        print(output)

    return success


def build_sdist() -> bool:
    """Build source distribution."""
    print("Building source distribution...")

    if not check_python():
        print("Python 3.12+ required")
        return False

    # Clean previous build dir
    if BUILD_DIR.exists():
        for f in BUILD_DIR.iterdir():
            if f.is_file():
                f.unlink()

    # Build sdist using pyproject.toml
    success, output = run_cmd(
        [
            sys.executable,
            "-m",
            "build",
            "--sdist",
            "--outdir",
            str(DIST_DIR),
        ]
    )

    if success:
        print("Source distribution build successful")
        # List sdist files
        sdist_files = list(DIST_DIR.glob("*.tar.gz"))
        for f in sdist_files:
            print(f"   {f.name} ({f.stat().st_size // 1024} KB)")
    else:
        print("Source distribution build failed")
        print(output)

    return success


def create_checksums() -> bool:
    """Create SHA256 checksums for distribution files."""
    print("Creating checksums...")

    if not DIST_DIR.exists():
        print("No distribution directory found")
        return False

    checksums = {}
    for f in DIST_DIR.iterdir():
        if f.is_file():
            try:
                import hashlib

                sha256 = hashlib.sha256()
                with open(f, "rb") as fh:
                    for chunk in iter(lambda: fh.read(8192), b""):
                        sha256.update(chunk)
                checksums[f.name] = sha256.hexdigest()
                print(f"   {f.name}: {sha256.hexdigest()[:16]}...")
            except Exception as e:
                print(f"   {f.name}: Error - {e}")

    # Write checksums file
    checksums_path = DIST_DIR / "CHECKSUMS.json"
    try:
        with open(checksums_path, "w") as f:
            json.dump(checksums, f, indent=2)
        print(f"Checksums written to {checksums_path.name}")
        return True
    except Exception as e:
        print(f"Failed to write checksums: {e}")
        return False


def main():
    """Main build and release entry point."""
    print("ZCoder Cross-Platform Build & Release")
    print("=" * 40)
    print(f"Platform: {get_platform()}")
    print(f"Python: {sys.version}")
    print(f"Date: {datetime.datetime.now().isoformat()}")
    print()

    # Ensure dist directory exists
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    # Check if we're in the right directory
    if not (REPO_DIR / "pyproject.toml").exists():
        print("pyproject.toml not found in repository root")
        print("Are you in the correct directory?")
        return 1

    # Build wheel
    print("-" * 40)
    wheel_success = build_wheel()
    print()

    # Build source dist
    print("-" * 40)
    sdist_success = build_sdist()
    print()

    # Create checksums
    print("-" * 40)
    checksums_success = create_checksums()
    print()

    # Summary
    print("=" * 40)
    print("Build Summary")
    print("=" * 40)
    print(f"  Wheel:    {'SUCCESS' if wheel_success else 'FAILED'}")
    print(f"  Sdist:    {'SUCCESS' if sdist_success else 'FAILED'}")
    print(f"  Checksums:{'SUCCESS' if checksums_success else 'FAILED'}")
    print()

    if wheel_success and sdist_success and checksums_success:
        print("All builds successful!")
        return 0
    else:
        print("Some builds failed - see errors above")
        return 1


if __name__ == "__main__":
    sys.exit(main())
