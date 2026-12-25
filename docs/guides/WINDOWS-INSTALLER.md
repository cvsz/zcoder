# ZCoder Windows installer (development candidate)

This builder packages the standalone ZCoder Windows executable in an NSIS setup program. A clean Windows VM install/uninstall and a valid timestamped Authenticode signature are required before production distribution. Merely compiling the installer does not establish either.

## Build

Use Windows Python 3.12+ and NSIS (makensis.exe). The existing standalone build helper creates an isolated build venv, installs PyInstaller there, and checks output paths. Do not run the build from WSL Python; it produces a Linux binary. Building does not require administrator permissions or run the setup program.

```powershell
# Unsigned development installer
pwsh -File scripts/build-installer.ps1
# Select explicit Python / NSIS tools, and a separate output directory
pwsh -File scripts/build-installer.ps1 -Python 'C:\Path\To\python.exe' -Makensis 'C:\Path\To\makensis.exe' -DistDir dist-dev
# Reuse an existing Windows standalone executable
pwsh -File scripts/build-installer.ps1 -SkipPyInstaller
# Rebuild and replace an existing output only when intended
pwsh -File scripts/build-installer.ps1 -Force
# Desktop variant with separate install directory and registry identity
pwsh -File scripts/build-installer.ps1 -Desktop
```

Output is `dist/zcoder-setup-<version>.exe` or `dist/zcoder-desktop-setup-<version>.exe`. The version is read from `pyproject.toml`. Use `-WorkDir` and `-BuildVenv` to select distinct, non-overlapping locations. The builder fails on compiler errors and stages setup output before replacing an existing file.

`make build-installer` and `make build-installer-force` require Windows Git Bash and PowerShell; unsupported hosts return a failure rather than reporting a successful build. `make full-build-installer` also runs the project's validation checks.

## Compile-only regression check

On Windows or Linux with NSIS installed, run `python scripts/check_windows_installer.py` (or pass `--makensis PATH`). This checks both setup definitions with a deliberately inert payload and treats compiler warnings as errors. It never runs either setup file; it is not a substitute for a real Windows binary or clean VM tests.

## Hosted Windows development CI

The `Windows Installer Development CI` workflow runs on relevant pull requests and can be dispatched after merge. A Linux staging job archives an explicit allowlist of tracked package/build inputs from the tested checkout, keeping the build context minimal. A disposable Windows runner verifies the archive digest, provisions pinned NSIS, runs the compile-only checker, builds an unsigned setup, and validates the CLI version/help/RAG-list and PE headers. A second step on a disposable GitHub-hosted Windows runner exercises unsigned CLI setup, same-version reinstall, and uninstall with isolated paths and sentinel data. The setup is never uploaded, published or signed by this workflow. Cross-version upgrade, desktop installation, production Authenticode and full runtime qualification remain separate gates. Never run the lifecycle smoke on a workstation or self-hosted runner.

## Contents and validation

- CLI defaults to `%ProgramFiles%\ZCoder`; desktop defaults to `%ProgramFiles%\ZCoder Desktop`.
- Setup includes a standalone executable, license, product-specific Start Menu shortcuts and uninstaller registration.
- App Paths registration supports launching via the Windows shell. Automatic machine/user PATH editing is intentionally omitted until ownership-safe install/uninstall tests are performed in a clean VM. To run the CLI from PowerShell use the exact installed path: `& 'C:\Program Files\ZCoder\zcoder.exe' --version`. Users may add the chosen directory to their own PATH manually if desired; the uninstaller does not edit PATH.
- Run installation and uninstallation only in a clean test VM before a release. Verify CLI `--version`, `--help`, RAG commands, shortcuts, upgrade/uninstall behavior, and that unrelated files and environment entries remain unchanged. Verify desktop launch separately for the desktop variant.

## Production signing

Use an authorized code-signing certificate; this workflow does not create or purchase one.

```powershell
# Set the appropriate ZCODER_CERT_THUMBPRINT or ZCODER_PFX and, if needed,
# ZCODER_PFX_PASSWORD privately before invoking this command.
pwsh -File scripts/build-installer.ps1 -Sign
```

`-Sign` is explicit and fail-closed: the staged installer must have a `Valid` Authenticode signature with timestamp before it is moved into the final output location. Credentials belonging to other products are not selected. Do not use a self-signed development certificate as production trust evidence. A real signed release additionally requires independent review, green hosted checks and production release qualification.
