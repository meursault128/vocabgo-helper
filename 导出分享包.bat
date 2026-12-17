@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

set "ENV_DIR=env"
set "PY_EXE="
if exist "%ENV_DIR%\.venv\Scripts\python.exe" (
    set "PY_EXE=%ENV_DIR%\.venv\Scripts\python.exe"
) else (
    python --version >nul 2>&1
    if %errorlevel%==0 (
        set "PY_EXE=python"
    )
)

if "%PY_EXE%"=="" (
    echo [ERROR] Python environment not found.
    pause
    exit /b 1
)

if not exist "%ENV_DIR%\data" mkdir "%ENV_DIR%\data"
"%PY_EXE%" -B -m unittest discover -s "%ENV_DIR%" -p "test_*.py" -q >"%ENV_DIR%\data\offline_check.txt" 2>&1
if errorlevel 1 (
    echo [STOP] Offline checks failed. See %ENV_DIR%\data\offline_check.txt
    pause
    exit /b 1
)

"%PY_EXE%" -B "%ENV_DIR%\export_share.py" %*
set "EXIT_CODE=%errorlevel%"
echo.
pause
exit /b %EXIT_CODE%
