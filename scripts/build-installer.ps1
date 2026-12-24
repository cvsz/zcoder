<#
.SYNOPSIS
    Builds a Windows setup installer without installing it on the build host.
.DESCRIPTION
    Uses the existing isolated standalone build workflow and NSIS. Development
    builds are unsigned by default. -Sign requires configured Authenticode
    credentials and a valid timestamped signature before the output is published.
#>
[CmdletBinding()]
param(
    [string]$DistDir = "dist",
    [string]$WorkDir = "build/pyinstaller",
    [string]$BuildVenv = ".build-venv",
    [string]$Python = "python.exe",
    [string]$Makensis,
    [switch]$Desktop,
    [switch]$Force,
    [switch]$SkipPyInstaller,
    [switch]$Sign,
    [switch]$SkipSign,
    [string]$Pfx = $env:ZCODER_PFX,
    [string]$Thumbprint = $env:ZCODER_CERT_THUMBPRINT
)
$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "A Windows Python build host is required" }
if ($Sign -and $SkipSign) { throw "Choose either -Sign or -SkipSign" }
if ($Sign -and -not ($Pfx -or $Thumbprint)) { throw "Configure ZCODER_PFX or ZCODER_CERT_THUMBPRINT before signing" }
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
function Resolve-BuildPath([string]$Path) {
    if ([IO.Path]::IsPathRooted($Path)) { return [IO.Path]::GetFullPath($Path) }
    return [IO.Path]::GetFullPath((Join-Path $RepoRoot $Path))
}
$DistDir = Resolve-BuildPath $DistDir
$WorkDir = Resolve-BuildPath $WorkDir
$BuildVenv = Resolve-BuildPath $BuildVenv
if ($DistDir -eq $RepoRoot -or $DistDir -eq [IO.Path]::GetPathRoot($DistDir)) { throw "Choose a dedicated output directory" }
$pythonCommand = Get-Command $Python -ErrorAction Stop
$Version = & $pythonCommand.Source -c "import os,sys,tomllib; assert os.name == 'nt' and sys.version_info >= (3,12), 'Windows Python 3.12+ required'; print(tomllib.load(open(sys.argv[1], 'rb'))['project']['version'])" (Join-Path $RepoRoot "pyproject.toml")
if ($LASTEXITCODE -ne 0 -or $Version -notmatch '^\d+\.\d+\.\d+$') { throw "Could not read a three-part project version with Windows Python" }
if (-not $Makensis) {
    $compiler = Get-Command makensis.exe -ErrorAction SilentlyContinue
    if ($compiler) { $Makensis = $compiler.Source }
    else {
        $Makensis = Join-Path ${env:ProgramFiles(x86)} "NSIS\makensis.exe"
    }
}
if (-not (Test-Path -LiteralPath $Makensis -PathType Leaf)) { throw "Install NSIS or pass -Makensis with the compiler path" }
$ExeName = if ($Desktop) { "zcoder-desktop" } else { "zcoder" }
$ProductName = if ($Desktop) { "ZCoder Desktop" } else { "ZCoder" }
$ProductKey = if ($Desktop) { "ZCoder Desktop" } else { "ZCoder" }
$SetupName = "$ExeName-setup-$Version.exe"
$SetupExe = Join-Path $DistDir $SetupName
$ExePath = Join-Path $DistDir "$ExeName.exe"
if ((Test-Path -LiteralPath $SetupExe) -and (-not $Force -or -not (Test-Path -LiteralPath $SetupExe -PathType Leaf))) {
    throw "Installer already exists. Use -Force to replace it: $SetupExe"
}
if (-not $SkipPyInstaller) {
    $buildArgs = @((Join-Path $RepoRoot "scripts/install.py"), "build", "--dist-dir", $DistDir, "--work-dir", $WorkDir, "--build-venv", $BuildVenv)
    if ($Desktop) { $buildArgs += "--desktop" }
    if ($Force) { $buildArgs += "--force" }
    & $pythonCommand.Source @buildArgs
    if ($LASTEXITCODE -ne 0) { throw "Standalone build failed ($LASTEXITCODE)" }
}
if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { throw "Windows standalone executable not found: $ExePath" }
$stream = [IO.File]::OpenRead($ExePath)
try { if ($stream.ReadByte() -ne 0x4D -or $stream.ReadByte() -ne 0x5A) { throw "Expected a Windows executable (PE/MZ): $ExePath" } }
finally { $stream.Dispose() }
$stageDir = Join-Path $DistDir (".installer-stage-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $stageDir | Out-Null
$stagedSetup = Join-Path $stageDir $SetupName
$installerArgs = @(
    "/WX", "/V2", "/DPRODUCT_VERSION=$Version", "/DPRODUCT_WIN_VERSION=$Version.0",
    "/DPRODUCT_NAME=$ProductName", "/DPRODUCT_KEY=$ProductKey", "/DPRODUCT_EXE=$ExeName.exe",
    "/DZCODER_EXE=$ExePath", "/DLICENSE_FILE=$(Join-Path $RepoRoot 'LICENSE')",
    "/DINSTALLER_OUT_FILE=$stagedSetup", (Join-Path $RepoRoot "installer/windows/zcoder-installer.nsi")
)
& $Makensis @installerArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $stagedSetup -PathType Leaf)) { throw "NSIS compilation failed; no setup published" }
if ($Sign) {
    $signArgs = @{
        SearchPath = $stageDir; FileFilter = @($SetupName); Pfx = $Pfx
        Password = $env:ZCODER_PFX_PASSWORD; Thumbprint = $Thumbprint
        Description = "$ProductName Setup"; DescriptionUrl = "https://github.com/cvsz/zcoder"
    }
    & (Join-Path $RepoRoot "scripts/sign_exe.ps1") @signArgs
    $signature = Get-AuthenticodeSignature -LiteralPath $stagedSetup
    if ($signature.Status -ne "Valid" -or -not $signature.TimeStamperCertificate) {
        throw "Valid timestamped Authenticode signature required; staged installer not published"
    }
} else { Write-Warning "Unsigned development installer; not a production release" }
if ((Test-Path -LiteralPath $SetupExe) -and -not $Force) { throw "Installer appeared while building; refusing to overwrite" }
Move-Item -LiteralPath $stagedSetup -Destination $SetupExe -Force:$Force
Remove-Item -LiteralPath $stageDir
Write-Host "Installer: $SetupExe ($([math]::Round((Get-Item -LiteralPath $SetupExe).Length / 1MB, 2)) MB)"
Write-Host "This script did not install or uninstall ZCoder. Validate in a clean Windows VM before distributing."
