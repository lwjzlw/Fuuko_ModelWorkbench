param([string]$EvidenceDirectory = '')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($EvidenceDirectory)) { $EvidenceDirectory = Join-Path $root 'work/window-state-20261013' }
$evidence = [IO.Path]::GetFullPath($EvidenceDirectory)
[void][IO.Directory]::CreateDirectory($evidence)
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
$output = Join-Path $evidence 'WindowStateTests.exe'
& $compiler /nologo /target:exe /platform:x64 /codepage:65001 ('/out:' + $output) /reference:System.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll (Join-Path $root 'desktop/WindowState.cs') (Join-Path $PSScriptRoot 'WindowStateTests.cs')
if ($LASTEXITCODE -ne 0) { throw 'Window state test compilation failed.' }
& $output $evidence
if ($LASTEXITCODE -ne 0) { throw 'Window state tests failed.' }
