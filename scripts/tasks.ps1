# Equivalente del Makefile para Windows/PowerShell.
# Uso: .\scripts\tasks.ps1 <tarea>   (install, css, migrate, run, worker, test, lint, format, ingest-now, check-feeds)
param([Parameter(Mandatory = $true)][string]$Task)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$tw = Join-Path $root ".tools\tailwindcss.exe"

switch ($Task) {
    "install"     { & $py -m pip install -e ".[dev]" }
    "css"         { & $tw -i tailwind/input.css -o app/web/static/app.css --minify }
    "migrate"     { & $py -m alembic upgrade head }
    "run"         {
        & $tw -i tailwind/input.css -o app/web/static/app.css --minify
        & $py -m alembic upgrade head
        & $py -m uvicorn app.web.main:app --reload --port 9080
    }
    "worker"      { & $py -m app.worker }
    "test"        { & $py -m pytest }
    "lint"        { & $py -m ruff check .; if ($?) { & $py -m ruff format --check . } }
    "format"      { & $py -m ruff format .; & $py -m ruff check --fix . }
    "ingest-now"  { & $py -m app.cli ingest-now }
    "check-feeds" { & $py -m app.cli check-feeds }
    default       { Write-Error "Tarea desconocida: $Task" }
}
exit $LASTEXITCODE
