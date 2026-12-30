<#
.SYNOPSIS
Registers a windowless Windows Scheduled Task to run SecondBrain capture tick + incremental FTS5 index.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,

    [Parameter(Mandatory = $false)]
    [string]$PythonExe = "",

    [Parameter(Mandatory = $false)]
    [string]$TaskName = "SecondBrain-Capture-Tick",

    [Parameter(Mandatory = $false)]
    [ValidateRange(1, 1440)]
    [int]$IntervalMinutes = 2
)

$ErrorActionPreference = "Stop"

$ResolvedRepo = (Resolve-Path -LiteralPath $RepoRoot).Path
if (-not (Test-Path -LiteralPath $ResolvedRepo -PathType Container)) {
    throw "RepoRoot is not a directory: $ResolvedRepo"
}
$IsCheckout = Test-Path -LiteralPath (Join-Path $ResolvedRepo "lever_secondbrain\capture\cli.py")
$IsWorkspace = (Test-Path -LiteralPath (Join-Path $ResolvedRepo ".runtime") -PathType Container) -or (Test-Path -LiteralPath (Join-Path $ResolvedRepo "vault") -PathType Container)
if (-not ($IsCheckout -or $IsWorkspace)) {
    throw "RepoRoot does not look like a SecondBrain checkout or workspace: $ResolvedRepo"
}

function Resolve-WindowlessPython {
    param([string]$Requested)

    if ($Requested) {
        $cand = (Resolve-Path -LiteralPath $Requested).Path
        $dir = Split-Path -Parent $cand
        $pyw = Join-Path $dir "pythonw.exe"
        if (Test-Path -LiteralPath $pyw) { return $pyw }
        return $cand
    }

    $wbRoot = Join-Path $env:USERPROFILE ".workbuddy\binaries\python\versions"
    if (Test-Path -LiteralPath $wbRoot) {
        $verDirs = Get-ChildItem -LiteralPath $wbRoot -Directory | Sort-Object Name -Descending
        foreach ($d in $verDirs) {
            $wbPyw = Join-Path $d.FullName "pythonw.exe"
            if (Test-Path -LiteralPath $wbPyw) { return $wbPyw }
            $wbPy = Join-Path $d.FullName "python.exe"
            if (Test-Path -LiteralPath $wbPy) { return $wbPy }
        }
    }

    foreach ($cmdName in @("pythonw", "python", "python3")) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) {
            $dir = Split-Path -Parent $cmd.Source
            $pyw = Join-Path $dir "pythonw.exe"
            if (Test-Path -LiteralPath $pyw) { return $pyw }
            return $cmd.Source
        }
    }

    throw "Could not find pythonw.exe or python.exe. Pass -PythonExe explicitly."
}

$ExecPath = Resolve-WindowlessPython -Requested $PythonExe
$Args = "-m lever_secondbrain.capture.cli tick --with-index --root `"$ResolvedRepo`""

$Action = New-ScheduledTaskAction -Execute $ExecPath -Argument $Args -WorkingDirectory $ResolvedRepo
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) `
    -RepetitionDuration (New-TimeSpan -Days 3650)
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -Hidden `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "SecondBrain incremental local capture tick and FTS5 index update (windowless)" `
    -Force | Out-Null

Write-Output "Registered scheduled task '$TaskName' using $ExecPath every $IntervalMinutes minute(s)."
