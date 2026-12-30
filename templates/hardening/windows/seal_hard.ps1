<#
.SYNOPSIS
Applies SecondBrain hard OS sealing (icacls owner Administrators + (R)/(RX,AD)) on Windows.
Run from an elevated Administrator PowerShell session or Task Scheduler SYSTEM/Admin task.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,

    [Parameter(Mandatory = $false)]
    [string]$PythonExe = "python.exe",

    [Parameter(Mandatory = $false)]
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ResolvedRepo = (Resolve-Path -LiteralPath $RepoRoot).Path

$ArgsList = @("-m", "lever_secondbrain.runtime.seal", "seal", "--root", $ResolvedRepo, "--mode", "hard", "--json")
if ($DryRun) {
    $ArgsList += "--dry-run"
} else {
    $ArgsList += "--apply"
}

& $PythonExe @ArgsList
if ($LASTEXITCODE -ne 0) {
    throw "SecondBrain hard seal failed with exit code $LASTEXITCODE"
}
