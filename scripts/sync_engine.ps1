# Copy the engine's source from the wispr-eval workspace into this repo (engine/), so the
# GitHub build can bundle it. Run after changing the engine:
#   powershell -File scripts\sync_engine.ps1
# Only code and tests are copied: never .env, recordings, results or the virtualenv.
param([string]$From = (Join-Path $PSScriptRoot "..\..\wispr-eval"))

$ErrorActionPreference = "Stop"
$to = Join-Path $PSScriptRoot "..\engine"
$from = (Resolve-Path $From).Path
if (Test-Path $to) { Remove-Item $to -Recurse -Force }
New-Item -ItemType Directory $to | Out-Null
foreach ($dir in "dictation_engine", "dictation_eval", "tests") {
    New-Item -ItemType Directory (Join-Path $to $dir) | Out-Null
    Get-ChildItem (Join-Path $from $dir) -File -Filter *.py | Copy-Item -Destination (Join-Path $to $dir)
}
Copy-Item (Join-Path $from "requirements.txt") $to
"engine source copied to $((Resolve-Path $to).Path)"
