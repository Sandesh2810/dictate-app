# Build the Microsoft Store package (Dictate_<version>_x64.msix) from a finished release build.
# The package is unsigned on purpose: the Store signs it after certification.
#
#   ./scripts/build_msix.ps1 -IdentityName 12345Name.Dictate -Publisher "CN=..." -PublisherDisplayName "Name"
#
# The three identity values come from Partner Center (Product management > Product identity).
# Without them the package still builds, with placeholder values, as a check that packaging works.
param(
    [string]$IdentityName = "Dictate.Placeholder",
    [string]$Publisher = "CN=Placeholder",
    [string]$PublisherDisplayName = "Dictate",
    [string]$Exe = "",
    [string]$Out = ""
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $Exe) { $Exe = Join-Path $root "src-tauri\target\release\dictate.exe" }
if (-not (Test-Path $Exe)) { throw "no release build at $Exe (run the tauri build first)" }
$engine = Join-Path $root "engine-bundle"
if (-not (Test-Path (Join-Path $engine "python\python.exe"))) { throw "no engine bundle (run scripts/bundle_engine.ps1 first)" }

# Store versions are four numbers and the last must be 0: 0.1.0 -> 0.1.0.0
$conf = Get-Content (Join-Path $root "src-tauri\tauri.conf.json") -Raw | ConvertFrom-Json
$parts = @($conf.version -split '[.-]' | Select-Object -First 3 | ForEach-Object { [int]$_ })
while ($parts.Count -lt 3) { $parts += 0 }
$version = ($parts + 0) -join '.'
if (-not $Out) { $Out = Join-Path $root "Dictate_$($conf.version)_x64.msix" }

$layout = Join-Path ([IO.Path]::GetTempPath()) "dictate-msix-layout"
if (Test-Path $layout) { Remove-Item $layout -Recurse -Force }
New-Item -ItemType Directory $layout | Out-Null
Copy-Item $Exe (Join-Path $layout "dictate.exe")
Copy-Item $engine (Join-Path $layout "engine") -Recurse
Copy-Item (Join-Path $root "msix\Assets") (Join-Path $layout "Assets") -Recurse

$xml = Get-Content (Join-Path $root "msix\AppxManifest.xml") -Raw
$esc = { param($s) [Security.SecurityElement]::Escape($s) }
$xml = $xml.Replace("{{IDENTITY_NAME}}", (& $esc $IdentityName)).Replace("{{PUBLISHER}}", (& $esc $Publisher)).
    Replace("{{PUBLISHER_DISPLAY_NAME}}", (& $esc $PublisherDisplayName)).Replace("{{VERSION}}", $version)
if ($xml -match '\{\{') { throw "a manifest placeholder was not filled in" }
$null = [xml]$xml   # must still be valid XML
Set-Content (Join-Path $layout "AppxManifest.xml") $xml -Encoding utf8

$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" -ErrorAction SilentlyContinue |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
if (-not $makeappx) { throw "makeappx.exe not found (install the Windows SDK)" }
& $makeappx.FullName pack /d $layout /p $Out /o
if ($LASTEXITCODE) { throw "makeappx failed" }
"{0} ({1:N1} MB, version {2})" -f $Out, ((Get-Item $Out).Length / 1MB), $version
