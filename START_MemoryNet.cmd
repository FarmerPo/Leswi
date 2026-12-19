@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -B -m memorynet.app
    goto end
)
for /d %%P in ("%LOCALAPPDATA%\Python\pythoncore-*") do if exist "%%~fP\python.exe" (
    "%%~fP\python.exe" -B -m memorynet.app
    goto end
)
python -B -m memorynet.app
:end
if errorlevel 1 pause
