@echo off
setlocal
call "%~dp0env.bat" || exit /b 1
"%BOT_PY%" -m streamlit run src/dashboard/app.py --server.address=127.0.0.1 --server.headless=true --browser.gatherUsageStats=false -- %*
exit /b %ERRORLEVEL%
