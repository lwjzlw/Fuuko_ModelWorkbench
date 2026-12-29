param([string]$OutputDirectory = '')
$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
$bin = if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { Join-Path $PSScriptRoot 'bin' } else { [IO.Path]::GetFullPath($OutputDirectory) }
[void][IO.Directory]::CreateDirectory($bin)
$output = Join-Path $bin 'ModelWorkbench.Picker.exe'
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 `
    ('/out:' + $output) ('/win32manifest:' + (Join-Path $PSScriptRoot 'app.manifest')) `
    /reference:System.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll `
    (Join-Path $PSScriptRoot 'AssemblyInfo.cs') (Join-Path $PSScriptRoot 'DesktopHostIdentity.cs') (Join-Path $PSScriptRoot 'Picker.cs')
if ($LASTEXITCODE -ne 0) { throw 'Native picker compilation failed.' }
Write-Output ('Built: ' + $output)
