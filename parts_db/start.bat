@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || goto fail
)
if not exist .venv\installed.txt (
  .venv\Scripts\python.exe -m pip install -q -r requirements.txt || goto fail
  echo ok> .venv\installed.txt
)
if not "%~1"=="" (
  .venv\Scripts\python.exe parts.py import "%~1" || goto fail
)
if not exist data\parts.db (
  .venv\Scripts\python.exe sample.py data\sample.xlsx || goto fail
  .venv\Scripts\python.exe parts.py import data\sample.xlsx || goto fail
)
.venv\Scripts\python.exe parts.py
goto end
:fail
echo.
echo Failed. Please check the message above.
:end
pause
