@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "ENV_DIR=.venv314"
set "PY=%ENV_DIR%\Scripts\python.exe"
set "CHECK=import sys,struct; sys.exit(0 if sys.version_info[:2]==(3,14) and struct.calcsize('P')==8 else 1)"
if not exist "requirements-dev.txt" goto missing
if not exist "%PY%" goto findpython
"%PY%" -c "%CHECK%" >nul 2>&1
if errorlevel 1 goto badenv
goto deps

:findpython
py -3.14 -c "%CHECK%" >nul 2>&1
if not errorlevel 1 goto launcher
python -c "%CHECK%" >nul 2>&1
if errorlevel 1 goto nopython
python -m venv "%ENV_DIR%"
if errorlevel 1 goto venvfailed
goto deps

:launcher
py -3.14 -m venv "%ENV_DIR%"
if errorlevel 1 goto venvfailed

:deps
"%PY%" --version
if not exist "%ENV_DIR%\ready-pg18-v1" goto install
"%PY%" -c "import aiogram, alembic, psycopg, postgresql_binaries, pytest, httpx" >nul 2>&1
if not errorlevel 1 goto menu
:install
echo Installing InvisiNote dependencies. First start needs internet access.
"%PY%" -m pip install --only-binary=:all: -r requirements-dev.txt
if errorlevel 1 goto installfailed
"%PY%" -m pip check
if errorlevel 1 goto installfailed
echo ok> "%ENV_DIR%\ready-pg18-v1"

:menu
echo 1. Local P1 demo - no keys
echo 2. Run tests
echo 3. Telegram - temporary database, bot token required, Groq optional
echo 4. Telegram - persistent PostgreSQL configured in .env
choice /c 1234 /n /m "Select 1-4: "
if errorlevel 5 goto failed
if errorlevel 4 goto prod
if errorlevel 3 goto real
if errorlevel 2 goto tests
if not errorlevel 1 goto failed
echo Starting PostgreSQL. The browser will open when the demo is ready.
"%PY%" -m tools.demo --open
goto finish
:tests
"%PY%" -m pytest -q
goto finish
:real
"%PY%" -m tools.telegram_demo
goto finish
:prod
"%PY%" -m app.bot
:finish
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%

:missing
echo Please extract the entire project before running start.cmd.
goto failed
:badenv
echo Existing .venv314 is incompatible. Rename that folder and run start.cmd again.
goto failed
:nopython
echo Python 3.14 x64 not found. Check py -3.14 --version or python --version.
goto failed
:venvfailed
echo Cannot create .venv314. Extract to a short writable path and try again.
goto failed
:installfailed
echo Dependency installation failed. Check the pip output above and your connection.
:failed
pause
exit /b 1
