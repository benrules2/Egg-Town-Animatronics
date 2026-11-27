# Starts the server with AI replies, keeping utterances in server\recordings.
# Any arguments replace the defaults, e.g.  .\run.ps1 --ai --voice-steps 32
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { throw "No .venv yet: run .\setup.ps1 first" }
if (-not (Test-Path server\.env)) { throw "No server\.env yet: run .\setup.ps1 first" }

$serverArgs = if ($args.Count) { $args } else { @("--ai", "--save") }
.venv\Scripts\python.exe server\server.py @serverArgs
