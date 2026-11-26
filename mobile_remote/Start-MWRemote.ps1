$ErrorActionPreference = 'Stop'
$pythonExe = (Get-Command python.exe -ErrorAction Stop).Source
$supervisor = Join-Path $PSScriptRoot 'supervisor.py'
Start-Process -FilePath $pythonExe -ArgumentList @('"' + $supervisor + '"') -WorkingDirectory (Split-Path -Parent $PSScriptRoot) -WindowStyle Hidden
