param([string]$OutputDirectory = '', [string]$HostFileName = '')
$ErrorActionPreference = 'Stop'
# Get-FileHash is a script function and may not autoload in a -NoProfile child.
Import-Module Microsoft.PowerShell.Utility -ErrorAction Stop
$version = '1.0.3650.58'
$expectedHash = '911A472128C82AC8BAA0C486C23342CC9DD6E7DC50D754E676726642CA065C60'
$url = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3650.58/microsoft.web.webview2.1.0.3650.58.nupkg'
$root = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($HostFileName)) {
    $identitySource = [IO.File]::ReadAllText((Join-Path $root 'DesktopHostIdentity.cs'))
    $HostFileName = [regex]::Match($identitySource, 'CurrentFileName = "([^"]+)"').Groups[1].Value
}
if ($HostFileName -notmatch '^ModelWorkbench\.Desktop(?:-[0-9]+(?:\.[0-9]+)*)?\.exe$') { throw 'Invalid desktop host file name.' }
$cache = Join-Path $root ('vendor/' + $version)
$candidate = -not [string]::IsNullOrWhiteSpace($OutputDirectory)
$bin = if ($candidate) { [IO.Path]::GetFullPath($OutputDirectory) } else { Join-Path $root 'bin' }
$licenses = if ($candidate) { Join-Path $bin 'licenses' } else { Join-Path $root 'licenses' }
$package = Join-Path $cache ('microsoft.web.webview2.' + $version + '.nupkg')
foreach ($directory in @($cache, $bin, $licenses)) { [void][IO.Directory]::CreateDirectory($directory) }
if (-not (Test-Path -LiteralPath $package)) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $package
}
if ((Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash -ne $expectedHash) {
    throw 'The fixed WebView2 SDK package SHA256 did not match; build stopped.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead($package)
try {
    $selected = @{
        'lib/net462/Microsoft.Web.WebView2.Core.dll' = (Join-Path $bin 'Microsoft.Web.WebView2.Core.dll')
        'lib/net462/Microsoft.Web.WebView2.WinForms.dll' = (Join-Path $bin 'Microsoft.Web.WebView2.WinForms.dll')
        'runtimes/win-x64/native/WebView2Loader.dll' = (Join-Path $bin 'WebView2Loader.dll')
        'LICENSE.txt' = (Join-Path $licenses 'Microsoft.Web.WebView2-LICENSE.txt')
    }
    foreach ($name in $selected.Keys) {
        $entry = $archive.GetEntry($name)
        if ($null -eq $entry) { throw ('Missing official SDK entry: ' + $name) }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $selected[$name], $true)
    }
} finally { $archive.Dispose() }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'The .NET Framework x64 C# compiler is unavailable.' }
$output = Join-Path $bin $HostFileName
$arguments = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    ('/out:' + $output), ('/win32manifest:' + (Join-Path $root 'app.manifest')),
    ('/win32icon:' + (Join-Path (Split-Path $root) 'workbench.ico')),
    '/reference:System.dll', '/reference:System.Core.dll', '/reference:System.Drawing.dll',
    '/reference:System.Windows.Forms.dll', '/reference:System.Web.Extensions.dll',
    ('/reference:' + (Join-Path $bin 'Microsoft.Web.WebView2.Core.dll')),
    ('/reference:' + (Join-Path $bin 'Microsoft.Web.WebView2.WinForms.dll')),
    (Join-Path $root 'AssemblyInfo.cs'), (Join-Path $root 'ShellIdentity.cs'), (Join-Path $root 'WindowState.cs'), (Join-Path $root 'Attention.cs'), (Join-Path $root 'Host.cs'))
& $compiler @arguments
if ($LASTEXITCODE -ne 0) { throw 'Desktop host compilation failed.' }
$configuration = '<?xml version="1.0" encoding="utf-8"?><configuration><startup useLegacyV2RuntimeActivationPolicy="true"><supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8" /></startup></configuration>'
[IO.File]::WriteAllText(($output + '.config'), $configuration, (New-Object Text.UTF8Encoding($false)))
$files = @($selected.Values) + @($output, ($output + '.config'))
$hashBase = if ($candidate) { $bin } else { $root }
$hashes = foreach ($file in $files) { [ordered]@{ path = $file.Substring($hashBase.Length + 1).Replace('\','/'); sha256 = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant() } }
$manifest = [ordered]@{ schema_version = 1; package = 'Microsoft.Web.WebView2'; version = $version;
    source = $url; package_sha256 = $expectedHash.ToLowerInvariant(); architecture = 'x64'; framework = 'net462 assemblies / .NET Framework 4.8 host';
    user_data_folder = '%MODEL_WORKBENCH_DATA_DIR% or %LOCALAPPDATA%\ModelWorkbench, + \WebView2'; single_sign_on_enabled = $false; browser_profiles_copied = $false; files = @($hashes) }
$manifestPath = if ($candidate) { Join-Path $bin 'dependency-manifest.json' } else { Join-Path $root 'dependency-manifest.json' }
[IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
Write-Output ('Built: ' + $output)
