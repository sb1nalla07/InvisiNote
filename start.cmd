@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv
  if errorlevel 1 goto failed
)
set "PY=.venv\Scripts\python.exe"
if not exist ".venv\invisinote-ready" (
  "%PY%" -m pip install -r requirements-dev.txt
  if errorlevel 1 goto failed
  echo ok> .venv\invisinote-ready
)
echo 1. Local P1 demo - no keys
echo 2. Run tests
echo 3. Telegram + Groq - temporary database, two keys required
echo 4. Telegram - persistent PostgreSQL configured in .env
choice /c 1234 /n /m "Select 1-4: "
if errorlevel 4 goto prod
if errorlevel 3 goto real
if errorlevel 2 goto tests
echo Open http://127.0.0.1:8765 after startup.
"%PY%" -m tools.demo
goto finish
:tests
"%PY%" -m pytest -q
goto finish
:real
"%PY%" -m tools.telegram_demo
goto finish
:prod
"%PY%" -m app.bot
goto finish
:failed
echo Install Python 3.12 x64 with the py launcher, check your internet connection and try again.
:finish
pause
