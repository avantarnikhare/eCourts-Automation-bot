@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%~dp0"

echo.
echo === eCourts local startup ===

where py >nul 2>&1
if not errorlevel 1 goto use_py
where python >nul 2>&1
if errorlevel 1 goto missing_python
set "PYTHON=python"
goto check_python

:use_py
set "PYTHON=py -3.14"

:check_python
%PYTHON% -c "import sys; sys.exit(0 if sys.version_info >= (3, 14, 10) else 1)" >nul 2>&1
if errorlevel 1 goto old_python

where node >nul 2>&1
if errorlevel 1 goto missing_node
node -e "process.exit(Number(process.versions.node.split('.')[0]) >= 20 ? 0 : 1)" >nul 2>&1
if errorlevel 1 goto old_node
where npm >nul 2>&1
if errorlevel 1 goto missing_npm

if not exist ".env" (
  copy ".env.example" ".env" >nul
  if errorlevel 1 goto setup_failed
)
if not exist "frontend\.env.local" (
  copy "frontend\.env.example" "frontend\.env.local" >nul
  if errorlevel 1 goto setup_failed
)

if not exist "backend\.venv\Scripts\python.exe" (
  echo Creating backend virtual environment...
  %PYTHON% -m venv backend\.venv
  if errorlevel 1 goto setup_failed
)

backend\.venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info >= (3, 14, 10) else 1)" >nul 2>&1
if errorlevel 1 goto old_backend_python

echo Checking backend dependencies...
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if errorlevel 1 goto setup_failed

echo Checking Playwright Chromium...
backend\.venv\Scripts\python.exe -m playwright install chromium
if errorlevel 1 goto setup_failed

echo Checking dashboard dependencies...
pushd frontend
call npm install --prefer-offline
if errorlevel 1 goto setup_failed
popd

where docker >nul 2>&1
if errorlevel 1 goto check_local_postgres
docker info >nul 2>&1
if errorlevel 1 goto check_local_postgres
echo Starting PostgreSQL with Docker Compose...
docker compose up -d db
if errorlevel 1 goto setup_failed
set "DB_WAIT=0"

:wait_for_db
docker compose exec -T db sh -c "pg_isready -U $POSTGRES_USER -d $POSTGRES_DB" >nul 2>&1
if not errorlevel 1 goto database_ready
set /a DB_WAIT+=1
if %DB_WAIT% GEQ 30 goto database_timeout
timeout /t 2 /nobreak >nul
goto wait_for_db

:check_local_postgres
where pg_isready >nul 2>&1
if errorlevel 1 goto missing_postgres
pg_isready -h localhost -p 5432 >nul 2>&1
if errorlevel 1 goto missing_postgres
echo Found a local PostgreSQL server. Confirm DATABASE_URL in .env matches its credentials.
goto database_ready

:database_ready
echo Starting FastAPI and Next.js in separate windows...
start "eCourts FastAPI" "%ComSpec%" /k "cd /d ""%ROOT%backend"" && ""%ROOT%backend\.venv\Scripts\python.exe"" -m app.serve"
start "eCourts Dashboard" "%ComSpec%" /k "cd /d ""%ROOT%frontend"" && npm run dev -- --hostname 127.0.0.1"
set "API_WAIT=0"

:wait_for_api
backend\.venv\Scripts\python.exe -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2); urllib.request.urlopen('http://127.0.0.1:8000/docs', timeout=2)" >nul 2>&1
if not errorlevel 1 goto api_ready
set /a API_WAIT+=1
if %API_WAIT% GEQ 30 goto api_timeout
timeout /t 2 /nobreak >nul
goto wait_for_api

:api_ready
echo FastAPI health endpoint and Swagger are responding.
set "WEB_WAIT=0"

:wait_for_frontend
backend\.venv\Scripts\python.exe -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/', timeout=2)" >nul 2>&1
if not errorlevel 1 goto frontend_ready
set /a WEB_WAIT+=1
if %WEB_WAIT% GEQ 30 goto frontend_timeout
timeout /t 2 /nobreak >nul
goto wait_for_frontend

:frontend_ready
echo Next.js dashboard is responding.
start "" "http://localhost:3000"
echo.
echo Startup completed. Check both terminal windows for further errors.
echo Dashboard: http://localhost:3000
echo Swagger:   http://localhost:8000/docs
echo Health:    http://localhost:8000/api/v1/health
echo.
pause
exit /b 0

:api_timeout
echo FastAPI did not become ready in 60 seconds. Check its terminal window for database or import errors.
goto setup_failed

:frontend_timeout
echo Next.js did not become ready in 60 seconds. Check its terminal window for build or dependency errors.
goto setup_failed

:missing_python
echo Python 3.14.10 or newer was not found. Install Python and enable the Python launcher or PATH, then run this file again.
goto setup_failed

:old_python
echo Python 3.14.10 or newer is required. Install a supported version, then run this file again.
goto setup_failed

:old_backend_python
echo The existing backend virtual environment uses Python older than 3.14.10. Recreate it using Python 3.14.10 without removing project files.
goto setup_failed

:missing_node
echo Node.js 20 or newer was not found. Install Node.js, then run this file again.
goto setup_failed

:old_node
echo Node.js 20 or newer is required. Install a supported version, then run this file again.
goto setup_failed

:missing_npm
echo npm was not found. Repair or reinstall Node.js, then run this file again.
goto setup_failed

:missing_postgres
echo PostgreSQL is unavailable. Start Docker Desktop, or install/start PostgreSQL and configure .env.
goto setup_failed

:database_timeout
echo PostgreSQL did not become ready within 60 seconds. Check Docker Desktop and try again.
goto setup_failed

:setup_failed
echo.
echo Startup stopped because a prerequisite or setup command failed.
echo Fix the message above, then run START_LOCAL.bat again.
echo.
pause
exit /b 1
