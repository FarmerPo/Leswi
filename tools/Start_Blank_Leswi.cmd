@echo off
setlocal
chcp 65001 >nul
title Leswi - 空白体验 A
set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe"
if not exist "%PYTHON_EXE%" (
    echo 没有找到本机的 Python 3.15，没有启动日常版。
    pause
    exit /b 1
)
if not exist "%~dp0start_blank_leswi.py" (
    echo 请把启动入口和 start_blank_leswi.py 放在同一个文件夹。
    pause
    exit /b 1
)
"%PYTHON_EXE%" -I -B "%~dp0start_blank_leswi.py" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
