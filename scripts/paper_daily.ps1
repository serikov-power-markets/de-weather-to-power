# Daily paper trading run on this machine (before 12:00 German time): forecast, settle, decide, commit the journal.
# Not scheduled by itself. To schedule it for 09:30 every day, run once:
#   schtasks /Create /SC DAILY /ST 09:30 /TN "paper-journal" /TR "powershell -ExecutionPolicy Bypass -File $PSCommandPath"
# Needs NTP_CLIENT_ID and NTP_CLIENT_SECRET in the user environment.
$ErrorActionPreference = "Continue"   # python writes warnings to the error stream
Set-Location (Join-Path $PSScriptRoot "..")
$env:PYTHONPATH = "src"
$env:PYTHONIOENCODING = "utf-8"
New-Item -ItemType Directory -Force data\logs | Out-Null
$log = "data\logs\paper_$(Get-Date -Format yyyy-MM-dd).log"
python -m wxpower.ops.cli daily --live *>> $log
python -m wxpower.paper settle *>> $log
python -m wxpower.paper decide *>> $log
git add journal
git commit -m "Paper trading journal, $(Get-Date -Format yyyy-MM-dd)" *>> $log
