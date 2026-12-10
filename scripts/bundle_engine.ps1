# Build engine-bundle/: the engine plus a private copy of Python, which the app ships in
# its "engine" folder (see bundle.resources in tauri.conf.json).
#
#   engine-bundle/
#     python/              python.org "embeddable" Python + websockets
#     dictation_engine/    the engine (from engine/)
#     dictation_eval/
#
# Needs a normal Python of the same version on PATH (used only to fetch websockets).
param([string]$Version = "")

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
$src = Join-Path $root "engine"
$out = Join-Path $root "engine-bundle"
if (-not $Version) { $Version = (python -c "import platform; print(platform.python_version())").Trim() }
$short = ($Version -split '\.')[0..1] -join ''          # 3.13.5 -> 313

if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory "$out\python" | Out-Null

$zip = Join-Path $env:RUNNER_TEMP "python-$Version-embed-amd64.zip"
if (-not $env:RUNNER_TEMP) { $zip = Join-Path $env:TEMP "python-$Version-embed-amd64.zip" }
Invoke-WebRequest "https://www.python.org/ftp/python/$Version/python-$Version-embed-amd64.zip" -OutFile $zip
Expand-Archive $zip "$out\python"

# The embeddable Python only searches the folders listed in its ._pth file.
$pth = Join-Path "$out\python" "python$short._pth"
@("python$short.zip", ".", "Lib\site-packages", "..", "import site") | Set-Content $pth -Encoding ascii

python -m pip install --disable-pip-version-check --no-compile --target "$out\python\Lib\site-packages" -r (Join-Path $src "requirements.txt")
if ($LASTEXITCODE) { throw "pip install failed" }

# Drop compiled extensions from pip packages (websockets' optional "speedups"): they are
# unsigned, Smart App Control blocks unsigned DLLs, and the packages fall back to pure Python.
# Python's own files from python.org are signed by the Python Software Foundation.
# Also pip's command-line launchers (websockets.exe), which the engine never uses.
Get-ChildItem "$out\python\Lib\site-packages" -Recurse -Include *.pyd, *.dll, *.exe | ForEach-Object {
    "removing unsigned extension: $($_.Name)"; Remove-Item $_.FullName
}

foreach ($pkg in "dictation_engine", "dictation_eval") { Copy-Item (Join-Path $src $pkg) $out -Recurse }

# Smoke test: the bundled Python can load the engine and its streaming library.
Push-Location $out
try {
    & "$out\python\python.exe" -c "import websockets, dictation_engine.serve, dictation_engine.stream as s; assert s.HAVE_WEBSOCKETS; print('engine bundle OK')"
    if ($LASTEXITCODE) { throw "the bundled engine does not load" }
    # Every executable file in the bundle must carry a valid signature (Smart App Control).
    $unsigned = Get-ChildItem $out -Recurse -Include *.exe, *.dll, *.pyd |
        Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne 'Valid' }
    if ($unsigned) { throw "unsigned files in the engine bundle: $($unsigned.Name -join ', ')" }
} finally { Pop-Location }
"{0:N1} MB in {1}" -f ((Get-ChildItem $out -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), $out
