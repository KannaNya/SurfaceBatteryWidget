@echo off
setlocal

set "PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if exist "%PYTHONW%" goto run

set "PYTHONW=%LOCALAPPDATA%\Python\bin\pythonw.exe"
if exist "%PYTHONW%" goto run

for /f "delims=" %%I in ('where pythonw.exe 2^>nul') do (
    echo "%%I" | findstr /i "WindowsApps" >nul || (
        set "PYTHONW=%%I"
        goto run
    )
)

set "PYTHONW=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\pythonw.exe"
if exist "%PYTHONW%" goto run

echo Python was not found. Install Python and run: python -m pip install -r requirements.txt
pause
exit /b 1

:run
start "" "%PYTHONW%" "%~dp0SurfaceBatteryWidgetV10.py"
