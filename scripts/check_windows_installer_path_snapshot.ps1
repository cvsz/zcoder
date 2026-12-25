# Read-only regression: PATH may expand differently when HOME variables change.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'windows_installer_path_snapshot.ps1')
$raw = '%USERPROFILE%\AppData\Local\Microsoft\WindowsApps'
$sample = [pscustomobject]@{ Exists = $true; Kind = [Microsoft.Win32.RegistryValueKind]::ExpandString; Value = $raw }
$machine = Get-InstallerPathState Machine
$user = Get-InstallerPathState User
$oldProfile = $env:USERPROFILE
try {
    $env:USERPROFILE = 'C:\synthetic-profile-before'
    $first = [Environment]::ExpandEnvironmentVariables($raw)
    $env:USERPROFILE = 'C:\synthetic-profile-after'
    $second = [Environment]::ExpandEnvironmentVariables($raw)
    if ($first -ceq $second) { throw 'Expansion fixture did not change' }
    Assert-InstallerPathStateUnchanged $sample $sample 'Synthetic unchanged persisted value'
    Assert-InstallerPathStateUnchanged $machine (Get-InstallerPathState Machine) 'Actual machine'
    Assert-InstallerPathStateUnchanged $user (Get-InstallerPathState User) 'Actual user'
} finally { $env:USERPROFILE = $oldProfile }
foreach ($changed in @(
    [pscustomobject]@{ Exists = $false; Kind = $null; Value = $null }
    [pscustomobject]@{ Exists = $true; Kind = [Microsoft.Win32.RegistryValueKind]::String; Value = $raw }
    [pscustomobject]@{ Exists = $true; Kind = [Microsoft.Win32.RegistryValueKind]::ExpandString; Value = $raw.ToLowerInvariant() }
    [pscustomobject]@{ Exists = $true; Kind = [Microsoft.Win32.RegistryValueKind]::ExpandString; Value = $raw + ';C:\extra' }
)) {
    $rejected = $false
    try { Assert-InstallerPathStateUnchanged $sample $changed 'Synthetic changed value' }
    catch { $rejected = $true }
    if (-not $rejected) { throw 'Changed persisted PATH was accepted' }
}
Write-Host 'Raw PATH snapshot regression passed: expansion drift ignored; actual persisted differences rejected.'
