$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'From the project directory, run uv sync --locked before launching the generator.'
}

Push-Location -LiteralPath $PSScriptRoot
try {
    & $python -m automation_seed.gui
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
