@echo off
setlocal
call "%~dp0env.bat" || exit /b 1
"%BOT_PY%" -m src.main %*
exit /b %ERRORLEVEL%
