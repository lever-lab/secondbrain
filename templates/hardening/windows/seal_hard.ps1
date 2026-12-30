<#
.SYNOPSIS
Applies SecondBrain hard OS sealing (icacls owner Administrators + (R)/(RX,AD)) on Windows.
Must execute from an Administrator-owned read-only staged directory (default:
%ProgramFiles%\SecondBrainSeal\), never directly from a user-writable checkout.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,

    [Parameter(Mandatory = $false)]
    [string]$CodeDir = (Join-Path $env:ProgramFiles "SecondBrainSeal"),

    [Parameter(Mandatory = $false)]
    [string]$PythonExe = "python.exe",

    [Parameter(Mandatory = $false)]
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ResolvedRepo = (Resolve-Path -LiteralPath $RepoRoot).Path
$ResolvedCode = (Resolve-Path -LiteralPath $CodeDir).Path
if (-not (Test-Path -LiteralPath (Join-Path $ResolvedCode "lever_secondbrain\runtime\seal.py") -PathType Leaf)) {
    throw "Staged lever_secondbrain code not found under protected CodeDir: $ResolvedCode"
}

$ArgsList = @("-s", "-m", "lever_secondbrain.runtime.seal", "seal", "--root", $ResolvedRepo, "--mode", "hard", "--json")
if ($DryRun) {
    $ArgsList += "--dry-run"
} else {
    $ArgsList += "--apply"
}

Push-Location -LiteralPath $ResolvedCode
try {
    & $PythonExe @ArgsList
    if ($LASTEXITCODE -ne 0) {
        throw "SecondBrain hard seal failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
