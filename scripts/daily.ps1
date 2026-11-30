# Daily research run for markets-lab. Research only: pulls public data, updates the paper
# log, and (with -Ai) asks the local Ollama model for a plain-English note.
# Nothing here places a bet, an order, a deposit or a trade.
#
# Run by hand:     powershell -NoProfile -ExecutionPolicy Bypass -File scripts\daily.ps1 -Ai
# Schedule it:     see README.md ("Run it every day"). This script does not create the task.

param(
    [switch]$Ai,
    [switch]$SkipStocks
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$logDir = Join-Path $repo "data\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("daily-{0}.log" -f (Get-Date -Format "yyyy-MM-dd"))

# ODDS_API_KEY is read from the user environment by the Python code if it is set.
$cli = Join-Path $repo ".venv\Scripts\markets-lab.exe"
$cliArgs = @("daily")
if ($Ai) { $cliArgs += "--ai" }
if ($SkipStocks) { $cliArgs += "--skip-stocks" }

& $cli @cliArgs *>&1 | Tee-Object -FilePath $log -Append
exit $LASTEXITCODE
