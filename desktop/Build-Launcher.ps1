param([string]$OutputDirectory = '')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$projectRoot = Split-Path $root
$bin = if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { Join-Path $root 'bin' } else { [IO.Path]::GetFullPath($OutputDirectory) }
[void][IO.Directory]::CreateDirectory($bin)
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'The .NET Framework x64 C# compiler is unavailable.' }
$output = Join-Path $bin 'ModelWorkbench.exe'
$compilerArguments = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    ('/out:' + $output), ('/win32manifest:' + (Join-Path $root 'app.manifest')),
    ('/win32icon:' + (Join-Path $projectRoot 'workbench.ico')),
    '/reference:System.dll', '/reference:System.Core.dll', '/reference:System.Drawing.dll',
    '/reference:System.Windows.Forms.dll', '/reference:System.Web.Extensions.dll',
    (Join-Path $root 'AssemblyInfo.cs'), (Join-Path $root 'ShellIdentity.cs'), (Join-Path $root 'DesktopHostIdentity.cs'), (Join-Path $root 'Launcher.cs'))
& $compiler @compilerArguments
if ($LASTEXITCODE -ne 0) { throw 'Stable launcher compilation failed.' }
$configuration = '<?xml version="1.0" encoding="utf-8"?><configuration><startup useLegacyV2RuntimeActivationPolicy="true"><supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8" /></startup></configuration>'
[IO.File]::WriteAllText(($output + '.config'), $configuration, (New-Object Text.UTF8Encoding($false)))
Write-Output ('Built stable launcher: ' + $output)
