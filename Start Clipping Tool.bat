@echo off
rem Double-click this file to start the Clipping Tool on Windows.
rem The first start installs everything it needs (about 5 minutes, once). Nothing is installed outside this folder.
setlocal EnableExtensions
chcp 65001 >nul
title Clipping Tool
cd /d "%~dp0"
set "APP=%~dp0"
if "%APP:~-1%"=="\" set "APP=%APP:~0,-1%"
set "TOOLS=%APP%\.tools"
set "UV=%TOOLS%\uv.exe"
set "PY=%APP%\.venv\Scripts\python.exe"
set "PYTHONUTF8=1"
set "UV_PYTHON_INSTALL_DIR=%TOOLS%\python"
set "UV_CACHE_DIR=%TOOLS%\cache"
set "UV_NO_CONFIG=1"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_LINK_MODE=copy"

cls
echo.
echo   ^> Clipping Tool
echo.

rem 1. A small helper (uv) that installs Python and the tool's parts. Downloaded from its official release and
rem    checked against its published fingerprint, so a damaged or altered download is never used.
if exist "%UV%" goto :python
echo   First start: getting everything ready. This happens only once and takes about 5 minutes.
echo.
if not exist "%TOOLS%" mkdir "%TOOLS%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $z=Join-Path $env:TOOLS 'uv.zip'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/astral-sh/uv/releases/download/0.13.9/uv-x86_64-pc-windows-msvc.zip' -OutFile $z; if ((Get-FileHash $z -Algorithm SHA256).Hash -ne 'edd61f7f5728a56cc62455386661860bdfc7bab65872f39b0c25bdcc1d8e1beb') { Remove-Item $z; throw 'The download was damaged. Please try again.' }; Expand-Archive -Force $z $env:TOOLS; Remove-Item $z"
if errorlevel 1 (
  set "WHY=Couldn't download the setup helper."
  goto :fail
)
if not exist "%UV%" (
  set "WHY=Couldn't unpack the setup helper."
  goto :fail
)

:python
rem 2. Python, just for this tool (re-created if the folder was moved).
set "LOC="
if exist "%APP%\.venv\location.txt" set /p LOC=<"%APP%\.venv\location.txt"
if not exist "%PY%" goto :makepy
if /i not "%LOC%"=="%APP%" goto :makepy
"%PY%" -c "" >nul 2>&1 || goto :makepy
goto :parts

:makepy
echo   Installing Python for the tool...
"%UV%" venv --clear --python 3.12 "%APP%\.venv" -q
if errorlevel 1 (
  set "WHY=Couldn't set up Python."
  goto :fail
)
>"%APP%\.venv\location.txt" <nul set /p "=%APP%"

:parts
rem 3. The tool's parts (quick when they're already installed).
echo   Checking the tool's parts...
"%UV%" pip install -q --python "%PY%" -r requirements.txt
if errorlevel 1 (
  set "WHY=Couldn't install the tool's parts."
  goto :fail
)
rem YouTube changes often, and older downloaders stop working: always get the newest one (skipped if offline).
"%UV%" pip install -q --python "%PY%" --upgrade yt-dlp yt-dlp-ejs >nul 2>&1

rem 4. Start. The browser opens by itself.
"%PY%" app.py --open
if errorlevel 1 (
  echo.
  echo   The tool stopped with an error, shown above.
  pause
)
exit /b 0

:fail
echo.
echo   X %WHY%
echo   Check that you're connected to the internet, then double-click "Start Clipping Tool" again.
echo   If it keeps happening, open "START HERE.html" and see Problems.
echo.
pause
exit /b 1
