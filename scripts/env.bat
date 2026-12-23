@echo off
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not defined BOT_ENV_FILE if exist "%LOCALAPPDATA%\consensus_hybrid_bot\.env" set "BOT_ENV_FILE=%LOCALAPPDATA%\consensus_hybrid_bot\.env"
set "BOT_PY=%CD%\.venv\Scripts\python.exe"
if exist "%BOT_PY%" exit /b 0
set "BOT_PY=%LOCALAPPDATA%\consensus_hybrid_bot\.venv\Scripts\python.exe"
if not defined BOT_HOME set "BOT_HOME=%LOCALAPPDATA%\consensus_hybrid_bot"
if exist "%BOT_PY%" exit /b 0
echo Ejecuta scripts\setup_windows.ps1 primero.
exit /b 1
