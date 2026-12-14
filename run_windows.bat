@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>nul
    if errorlevel 1 (
        python -m venv .venv || goto :setup_error
    ) else (
        py -3.12 -V >nul 2>nul
        if errorlevel 1 (
            py -3.11 -m venv .venv || goto :setup_error
        ) else (
            py -3.12 -m venv .venv || goto :setup_error
        )
    )
)

".venv\Scripts\python.exe" -m pip --disable-pip-version-check --no-input install -r requirements.txt || goto :setup_error
set "DICOM_PREFLIGHT_LOCAL=1"
".venv\Scripts\python.exe" -m streamlit run app.py --server.address 127.0.0.1
exit /b %errorlevel%

:setup_error
echo Setup failed. Install 64-bit Python 3.11 or 3.12, then run this launcher again.
pause
exit /b 1
