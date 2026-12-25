# Compare persisted PATH, not environment-expanded values dependent on test HOME.
function Get-InstallerPathState([ValidateSet('Machine', 'User')][string]$Scope) {
    $key = if ($Scope -eq 'Machine') {
        [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Control\Session Manager\Environment')
    } else {
        [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    }
    if (-not $key) { return [pscustomobject]@{ Exists = $false; Kind = $null; Value = $null } }
    try {
        if ('Path' -notin $key.GetValueNames()) {
            return [pscustomobject]@{ Exists = $false; Kind = $null; Value = $null }
        }
        $kind = $key.GetValueKind('Path')
        $raw = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        if ($raw -isnot [string]) { throw "Unexpected $Scope PATH registry value type" }
        return [pscustomobject]@{ Exists = $true; Kind = $kind; Value = $raw }
    } finally { $key.Dispose() }
}

function Assert-InstallerPathStateUnchanged($Before, $After, [string]$Label) {
    if ($Before.Exists -ne $After.Exists -or $Before.Kind -ne $After.Kind -or
        -not [string]::Equals($Before.Value, $After.Value, [StringComparison]::Ordinal)) {
        throw "$Label persisted PATH changed"
    }
}
