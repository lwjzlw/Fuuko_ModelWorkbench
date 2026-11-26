$ErrorActionPreference = 'Stop'
$pythonExe = (Get-Command python.exe -ErrorAction Stop).Source
$remoteState = (& $pythonExe (Join-Path $PSScriptRoot 'remote_paths.py') state-dir).Trim()
if (Test-Path -LiteralPath $remoteState) {
    [IO.File]::WriteAllText((Join-Path $remoteState 'stop.request'), 'stop')
}
# Only the two children owned by this supervisor stop. MW and its tasks keep running.
