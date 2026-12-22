@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv || python -m venv .venv || goto nopython
)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto failed
if not exist ".env" copy ".env.example" ".env" >nul
".venv\Scripts\python.exe" -m kb start || goto failed
goto end
:nopython
echo Python 3.11 or newer is required: https://www.python.org/downloads/
:failed
echo Failed. See the message above.
pause
:end
