<#
.SYNOPSIS
Registers an elevated Windows Scheduled Task to run nightly SecondBrain hard OS sealing.
Requires Administrator privileges.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,

    [Parameter(Mandatory = $false)]
    [string]$PythonExe = "",

    [Parameter(Mandatory = $false)]
    [string]$TaskName = "SecondBrain-Hard-Seal",

    [Parameter(Mandatory = $false)]
    [string]$RunAt = "03:30"
)

$ErrorActionPreference = "Stop"
$ResolvedRepo = (Resolve-Path -LiteralPath $RepoRoot).Path
$ScriptPath = Join-Path $ResolvedRepo "templates\hardening\windows\seal_hard.ps1"
if (-not (Test-Path -LiteralPath $ScriptPath -PathType Leaf)) {
    throw "seal_hard.ps1 not found under $ResolvedRepo"
}

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python3 -ErrorAction SilentlyContinue }
    if (-not $cmd) { throw "Could not locate python.exe; pass -PythonExe explicitly." }
    $PythonExe = $cmd.Source
} else {
    $PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
}

$ArgString = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -RepoRoot `"$ResolvedRepo`" -PythonExe `"$PythonExe`""
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ArgString -WorkingDirectory $ResolvedRepo
$Trigger = New-ScheduledTaskTrigger -Daily -At $RunAt
$Principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden -StartWhenAvailable

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "SecondBrain nightly hard OS seal (icacls Administrators ACL protection)" `
    -Force | Out-Null

Write-Output "Registered elevated task '$TaskName' daily at $RunAt for $ResolvedRepo."
