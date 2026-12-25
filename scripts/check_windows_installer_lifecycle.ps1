# Requires a disposable GitHub-hosted Windows runner, never a developer workstation.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Setup,
    [Parameter(Mandatory)][string]$Version
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or $env:GITHUB_ACTIONS -ne 'true' -or
    $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or
    $env:ZCODER_INSTALL_SMOKE_RUNNER -ne 'github-hosted' -or -not $env:RUNNER_TEMP) {
    throw 'Installer lifecycle smoke is restricted to disposable GitHub-hosted Windows runners'
}
if (-not [Environment]::Is64BitProcess) { throw '64-bit PowerShell required' }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Hosted runner must already have Administrator rights'
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid version' }
$root = [IO.Path]::GetFullPath($env:RUNNER_TEMP)
$setupPath = (Resolve-Path -LiteralPath $Setup).Path
if (-not $setupPath.StartsWith($root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Setup must be within runner temp'
}
if ((Get-AuthenticodeSignature -LiteralPath $setupPath).Status -ne 'NotSigned') {
    throw 'Expected unsigned development setup'
}
$workspace = Join-Path $root ('zcoder-lifecycle-' + [Guid]::NewGuid().ToString('N'))
$target = Join-Path $workspace 'install'
$testHome = Join-Path $workspace 'home'
$copyUninstall = Join-Path $workspace 'uninstall-copy.exe'
$programs = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonPrograms)
if (-not $programs) { throw 'Common Start Menu directory unavailable' }
$shortcutDir = Join-Path $programs 'ZCoder'
$productReg = 'HKLM:\Software\ZEAZDEV\ZCoder'
$uninstallReg = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ZCoder'
$appReg = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\App Paths\zcoder.exe'
foreach ($path in @($target, $shortcutDir, $productReg, $uninstallReg, $appReg)) {
    if (Test-Path -LiteralPath $path) { throw "Runner not clean: $path" }
}
. (Join-Path $PSScriptRoot 'windows_installer_path_snapshot.ps1')
$machinePath = Get-InstallerPathState Machine
$userPath = Get-InstallerPathState User
New-Item -ItemType Directory -Path $target, $testHome | Out-Null
$env:HOME = $testHome
$env:USERPROFILE = $testHome
$env:APPDATA = $testHome
$env:LOCALAPPDATA = $testHome
$configSentinel = Join-Path $testHome '.zcoder-config.json'
$unrelated = Join-Path $target 'unrelated.txt'
# Keep the config valid and use an isolated empty RAG store.
Set-Content -LiteralPath $configSentinel -Value '{"__version__":"1.0.0","theme":"default"}' -NoNewline
$configHash = (Get-FileHash -LiteralPath $configSentinel).Hash

function Assert-Preserved([string]$Stage, [switch]$CheckUnrelated) {
    if ((Get-FileHash -LiteralPath $configSentinel).Hash -cne $configHash) { throw "$Stage changed config sentinel" }
    if ($CheckUnrelated -and (Get-FileHash -LiteralPath $unrelated).Hash -cne $unrelatedHash) { throw "$Stage changed unrelated install file" }
    Assert-InstallerPathStateUnchanged $machinePath (Get-InstallerPathState Machine) "$Stage machine"
    Assert-InstallerPathStateUnchanged $userPath (Get-InstallerPathState User) "$Stage user"
    Write-Host "$Stage preserved config, persisted PATH and applicable unrelated file"
}
function Invoke-Bounded([string]$File, [string]$Arguments) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -PassThru -WindowStyle Hidden
    try {
        if (-not $process.WaitForExit(120000)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
            throw 'Installer process exceeded 120 seconds'
        }
        if ($process.ExitCode -ne 0) { throw "Installer process exit code $($process.ExitCode)" }
    } finally { $process.Dispose() }
}

function Assert-Installed {
    $cli = Join-Path $target 'zcoder.exe'
    foreach ($name in @('zcoder.exe', 'LICENSE', 'Uninstall.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $target $name) -PathType Leaf)) { throw "Missing $name" }
    }
    if ((Get-ItemPropertyValue -LiteralPath $productReg -Name InstallDir) -ne $target -or
        (Get-ItemPropertyValue -LiteralPath $productReg -Name Version) -ne $Version -or
        (Get-ItemPropertyValue -LiteralPath $uninstallReg -Name InstallLocation) -ne $target -or
        (Get-ItemPropertyValue -LiteralPath $uninstallReg -Name DisplayVersion) -ne $Version -or
        (Get-Item -LiteralPath $appReg).GetValue('') -ne $cli -or
        (Get-ItemPropertyValue -LiteralPath $appReg -Name Path) -ne $target) {
        throw 'Registered install path/version mismatch'
    }
    $shell = New-Object -ComObject WScript.Shell
    foreach ($link in @(@('ZCoder.lnk', $cli), @('Uninstall.lnk', (Join-Path $target 'Uninstall.exe')))) {
        $linkPath = Join-Path $shortcutDir $link[0]
        if (-not (Test-Path -LiteralPath $linkPath -PathType Leaf) -or
            $shell.CreateShortcut($linkPath).TargetPath -ne $link[1]) { throw 'Shortcut target mismatch' }
    }
    Push-Location $testHome
    try {
        $reported = & $cli --version
        if ($LASTEXITCODE -ne 0 -or ($reported -join ' ') -notmatch [regex]::Escape($Version)) { throw 'Installed CLI version failed' }
        & $cli --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Installed CLI help failed' }
        $rag = & $cli --rag-list --rag-tenant ci-smoke
        if ($LASTEXITCODE -ne 0 -or ($rag -join ' ').Trim() -ne 'No RAG indexes found.') { throw 'Installed CLI RAG list failed' }
    } finally { Pop-Location }
}

# NSIS requires /D= and _?= to be last and unquoted, including paths with spaces.
Invoke-Bounded $setupPath "/S /D=$target"
Assert-Preserved 'Install'
Assert-Installed
Assert-Preserved 'Installed CLI checks'
Set-Content -LiteralPath $unrelated -Value 'preserve unrelated data' -NoNewline
$unrelatedHash = (Get-FileHash -LiteralPath $unrelated).Hash
Invoke-Bounded $setupPath "/S /D=$target"
Assert-Preserved 'Reinstall' -CheckUnrelated
Assert-Installed
Assert-Preserved 'Reinstalled CLI checks' -CheckUnrelated

# Run an isolated copy with _?= so the real uninstaller may remove itself
# and the caller waits for completion rather than a detached NSIS child.
Copy-Item -LiteralPath (Join-Path $target 'Uninstall.exe') -Destination $copyUninstall
Invoke-Bounded $copyUninstall "/S _?=$target"
foreach ($path in @((Join-Path $target 'zcoder.exe'), (Join-Path $target 'LICENSE'),
    (Join-Path $target 'Uninstall.exe'), $shortcutDir, $productReg, $uninstallReg, $appReg)) {
    if (Test-Path -LiteralPath $path) { throw "Uninstall left product path: $path" }
}
Assert-Preserved 'Uninstall' -CheckUnrelated
Write-Host 'Hosted unsigned CLI installer: install, same-version reinstall and uninstall passed'