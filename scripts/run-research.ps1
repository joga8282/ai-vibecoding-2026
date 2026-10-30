$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Research environment is missing. Run .\scripts\install-research.ps1 first."
}

$researchDb = [System.IO.Path]::GetFullPath((Join-Path $projectRoot "data\research\research.db"))
$paperDb = [System.IO.Path]::GetFullPath((Join-Path $projectRoot "data\auto_trader.db"))
$liveDb = [System.IO.Path]::GetFullPath((Join-Path $projectRoot "data\live_trader.db"))
if ($researchDb -eq $paperDb -or $researchDb -eq $liveDb) {
    throw "Research database path overlaps a trading database path."
}

$env:RESEARCH_DATABASE_PATH = $researchDb
$env:RESEARCH_DOCUMENTS_PATH = Join-Path $projectRoot "data\research\documents"
Push-Location $projectRoot
try {
    & $python -m uvicorn app.research.standalone:app --host 127.0.0.1 --port 8010
} finally {
    Pop-Location
}
