@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv
    if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" -c "import openpyxl, playwright" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements-web.txt
    if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" local_web.py %*
if not errorlevel 1 exit /b 0
:fail
pause
exit /b 1
