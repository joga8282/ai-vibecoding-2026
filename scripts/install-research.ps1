$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    $basePython = Get-Command python -ErrorAction Stop
    & $basePython.Source -m venv (Join-Path $projectRoot ".venv")
}

& $python -m pip install -r (Join-Path $projectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }

$tessdataPath = Join-Path $projectRoot ".tools\tesseract\tessdata"
New-Item -ItemType Directory -Path $tessdataPath -Force | Out-Null
$languageModels = @(
    @{ Name = "eng.traineddata"; Hash = "7D4322BD2A7749724879683FC3912CB542F19906C83BCC1A52132556427170B2" },
    @{ Name = "kor.traineddata"; Hash = "6B85E11D9BBF07863B97B3523B1B112844C43E713DF8B66418A081FD1060B3B2" }
)
foreach ($model in $languageModels) {
    $targetPath = Join-Path $tessdataPath $model.Name
    if (Test-Path -LiteralPath $targetPath) {
        $existingHash = (Get-FileHash -LiteralPath $targetPath -Algorithm SHA256).Hash
        if ($existingHash -ne $model.Hash) { throw "Existing OCR model checksum differs; left unchanged: $($model.Name)" }
        continue
    }
    $temporaryPath = Join-Path ([System.IO.Path]::GetTempPath()) ("research-" + [guid]::NewGuid().ToString("N") + ".traineddata")
    try {
        $url = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/$($model.Name)"
        Invoke-WebRequest -Uri $url -OutFile $temporaryPath
        $downloadedHash = (Get-FileHash -LiteralPath $temporaryPath -Algorithm SHA256).Hash
        if ($downloadedHash -ne $model.Hash) { throw "Downloaded OCR model checksum verification failed: $($model.Name)" }
        Move-Item -LiteralPath $temporaryPath -Destination $targetPath
    } finally {
        if (Test-Path -LiteralPath $temporaryPath) { Remove-Item -LiteralPath $temporaryPath }
    }
}

Write-Host "Research dependencies and checksum-verified OCR language models are installed. No .env or trading database was read or changed."
Write-Host "Start the isolated service with: .\scripts\run-research.ps1"
