# Build dist/Dictate-<version>-windows.zip: Dictate as plain Python running on python.org's
# own "embeddable" Python, so every program file in it carries the Python Software
# Foundation's signature and Smart App Control lets it run. Dictate itself needs no signature.
#
#   Dictate/
#     Dictate.exe          python.org's pythonw.exe under another name (same signed file)
#     python*.dll, *.pyd   the rest of python.org's embeddable Python
#     Lib/site-packages/   websockets (pure Python) + dictate_autorun.pth
#     app/                 the Dictate app (app/dictate, app/dictate_autorun.py)
#     engine/              the speech engine (dictation_engine, dictation_eval)
#
# Needs a normal Python of the same version on PATH (used only to fetch websockets).
param([string]$Version = "")

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
if (-not $Version) { $Version = (python -c "import platform; print(platform.python_version())").Trim() }
$short = ($Version -split '\.')[0..1] -join ''          # 3.15.2 -> 315
$appVersion = (Select-String -Path (Join-Path $root "app\dictate\__init__.py") -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value

$dist = Join-Path $root "dist"
$out = Join-Path $dist "Dictate"
if (Test-Path $dist) { Remove-Item $dist -Recurse -Force }
New-Item -ItemType Directory $out | Out-Null

$tmp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
$zip = Join-Path $tmp "python-$Version-embed-amd64.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$Version/python-$Version-embed-amd64.zip" -OutFile $zip
Expand-Archive $zip $out

# The launcher: the very same signed file as pythonw.exe. dictate_autorun.pth makes a
# double-click on it (no arguments) start Dictate.
Copy-Item "$out\pythonw.exe" "$out\Dictate.exe"

# The embeddable Python only searches the folders listed in its ._pth file.
@("python$short.zip", ".", "Lib\site-packages", "app", "engine", "import site") |
    Set-Content (Join-Path $out "python$short._pth") -Encoding ascii

$site = Join-Path $out "Lib\site-packages"
python -m pip install --disable-pip-version-check --no-compile --target $site -r (Join-Path $root "engine\requirements.txt")
if ($LASTEXITCODE) { throw "pip install failed" }
# Drop compiled extensions from pip packages (websockets' optional "speedups") and pip's
# launchers: they are unsigned, and the packages fall back to pure Python.
Get-ChildItem $site -Recurse -Include *.pyd, *.dll, *.exe | ForEach-Object {
    "removing unsigned file: $($_.Name)"; Remove-Item $_.FullName
}
"import dictate_autorun" | Set-Content (Join-Path $site "dictate_autorun.pth") -Encoding ascii

New-Item -ItemType Directory "$out\app", "$out\engine" | Out-Null
Copy-Item (Join-Path $root "app\dictate") "$out\app" -Recurse
Copy-Item (Join-Path $root "app\dictate_autorun.py") "$out\app"
foreach ($pkg in "dictation_engine", "dictation_eval") { Copy-Item (Join-Path $root "engine\$pkg") "$out\engine" -Recurse }
Get-ChildItem $out -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Copy-Item (Join-Path $root "NOTICE.txt") "$out\NOTICE.txt"
@"
Dictate $appVersion
==================

Start: double-click Dictate.exe. The first time, it opens Settings: paste your Deepgram
and Anthropic keys and save. Then hold Ctrl + Alt anywhere, talk, and let go: the text
is typed where your cursor is. Dictate lives in the tray (the hidden icons by the clock):
click it for History, right-click for Settings and Quit.

It starts with Windows and adds itself to the Start menu (turn that off in Settings).

Dictate.exe is Python's own pythonw.exe from python.org, signed by the Python Software
Foundation; the app is the Python code in the app and engine folders.

Remove: Quit from the tray, turn off "Start with Windows" first if you like, then delete
this folder and the Dictate shortcut in the Start menu.
"@ | Set-Content (Join-Path $out "README.txt") -Encoding utf8

# Smoke test: the bundled Python loads the app and the engine with its streaming library,
# and the autorun hook does nothing for a normal Python run.
& "$out\python.exe" -c "import dictate.main, dictate.ui, dictate.web, dictation_engine.serve, dictation_engine.stream as s; assert s.HAVE_WEBSOCKETS; print('bundle OK')"
if ($LASTEXITCODE) { throw "the bundle does not load" }

# Every program file must carry a valid signature (Smart App Control).
$unsigned = Get-ChildItem $out -Recurse -Include *.exe, *.dll, *.pyd |
    Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne 'Valid' }
if ($unsigned) { throw "unsigned files in the bundle: $($unsigned.Name -join ', ')" }
$d = Get-AuthenticodeSignature "$out\Dictate.exe"
"Dictate.exe: $($d.Status), $($d.SignerCertificate.Subject -replace ',.*','')"

$final = Join-Path $dist "Dictate-$appVersion-windows.zip"
Compress-Archive -Path $out -DestinationPath $final
"{0:N1} MB: {1}" -f ((Get-Item $final).Length / 1MB), $final
