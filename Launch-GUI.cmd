@echo off
setlocal
set "generator_python=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%generator_python%" (
    echo The project environment is missing. Run uv sync --locked from the project folder first.
    pause
    exit /b 1
)
start "" /d "%~dp0" "%generator_python%" -m automation_seed.gui
