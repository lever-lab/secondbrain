# Windows Windowless Background Capture Templates

These PowerShell scripts register and remove a native Windows Task Scheduler job that runs SecondBrain's incremental capture and FTS5 indexing loop silently in the background with **no flashing console window**.

## Prerequisites

1. A local SecondBrain checkout with `.runtime/capture_sources.toml` already configured (`python -m lever_secondbrain.capture.cli discover --write-config`).
2. Python 3.9+ (either system `python.exe` / `pythonw.exe` or WorkBuddy's bundled `%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\pythonw.exe`).

## Register the Background Task

Run from PowerShell (no Administrator privileges required; registers under the current user):

```powershell
powershell -ExecutionPolicy Bypass -File .\templates\windows\register_capture_task.ps1 `
  -RepoRoot "D:\path\to\secondbrain" `
  -IntervalMinutes 2
```

- Automatically prefers `pythonw.exe` located alongside your chosen `python.exe` (or auto-detects WorkBuddy's bundled Python) so zero terminal window pops up.
- Calls `pythonw.exe -m lever_secondbrain.capture.cli tick --with-index --root <RepoRoot>` on each interval.
- You can pass `-PythonExe "C:\path\to\pythonw.exe"` explicitly to pin an interpreter.

## Remove the Background Task

```powershell
powershell -ExecutionPolicy Bypass -File .\templates\windows\unregister_capture_task.ps1
```
