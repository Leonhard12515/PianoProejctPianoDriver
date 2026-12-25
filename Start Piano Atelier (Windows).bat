@echo off
rem Double-click to start Piano Atelier on Windows. Closing this window stops it.
rem The first start downloads Python and three small packages into the .runtime folder.
rem Deleting this folder removes everything again.
setlocal
title Piano Atelier
cd /d "%~dp0"
set "RUNTIME=%~dp0.runtime"
set "UV=%RUNTIME%\uv\uv.exe"
set "UV_PYTHON_INSTALL_DIR=%RUNTIME%\python"
set "UV_CACHE_DIR=%RUNTIME%\cache"
set "UV_PROJECT_ENVIRONMENT=%RUNTIME%\venv"
set "UV_PYTHON_PREFERENCE=only-managed"
set "PYTHONUTF8=1"

if exist "%UV%" goto start
echo First start: downloading Python. This needs the internet and takes a minute or two.
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; $env:UV_UNMANAGED_INSTALL = $env:RUNTIME + '\uv'; irm https://astral.sh/uv/0.12.17/install.ps1 | iex"
if not exist "%UV%" (
  echo.
  echo Piano Atelier could not start. Check the internet connection and try again.
  pause
  exit /b 1
)

:start
"%UV%" run --frozen --python 3.12 python -m PianoStudio.server --open
if errorlevel 1 (
  echo.
  echo Piano Atelier could not start. The messages above say why.
  pause
  exit /b 1
)
