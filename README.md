# eCourts India Automation Bot

A local-development monorepo for searching publicly available eCourts case information by CNR, recording case history, and saving linked orders as PDFs.

## Requirements

- Python 3.14.10 or newer
- Node.js 20+
- Docker Desktop with Docker Compose (or a local PostgreSQL 16 instance)
- Playwright Chromium (installed by the backend setup below)

## Start locally

1. Install Python 3.14.10 or newer, Node.js 20+, and Docker Desktop. Start Docker Desktop and wait for it to finish starting.
2. Double-click `START_LOCAL.bat`. It creates local environment files if absent, starts PostgreSQL, installs missing Python and Node packages, installs Playwright Chromium, and opens separate API and dashboard terminal windows.
3. Open <http://localhost:3000>. The API health check is at <http://localhost:8000/api/v1/health> and Swagger is at <http://localhost:8000/docs>.

The starter batch file does not install Python, Node.js, or Docker Desktop. It uses `py -3.14` when the Windows Python launcher is available and requires Python 3.14.10 or newer, including in an existing backend virtual environment. If a prerequisite is missing, install it and reopen the batch file. If you use an already-installed local PostgreSQL server instead of Docker, update `DATABASE_URL` in the root `.env` to match that server.

On Windows, start the backend with `python -m app.serve` from the `backend` directory. This keeps Uvicorn reload enabled while explicitly using a Proactor event loop, which supports the subprocesses required by Playwright's Async API. Starting Uvicorn directly with `--reload` selects a Selector event loop on Windows and is not compatible with Playwright subprocess startup.

## Verification

From the repository root in PowerShell, run the focused backend checks:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -c "import sys; print(sys.version); assert sys.version_info >= (3, 14, 10)"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
Pop-Location
```

The normal Windows unit tests verify Proactor loop selection and the background-job error boundary. To separately run the real Chromium smoke test, set `$env:RUN_PLAYWRIGHT_BROWSER_TEST = "1"` before running the tests. These checks do not contact eCourts or prove a case search succeeded. For a live search, start the API and dashboard, submit a valid CNR in the dashboard, and enter the official portal CAPTCHA manually.

To run the new-case relationship persistence regression against the configured PostgreSQL database, set `$env:RUN_DATABASE_TESTS = "1"` before running the tests. It uses a unique temporary CNR inside a transaction and rolls the transaction back.

To check API and database startup, run the app with `START_LOCAL.bat`, then visit `http://localhost:8000/api/v1/health`. To check the frontend build and dependency advisories from PowerShell, run `npm.cmd run build` and `npm.cmd audit` in `frontend`. Review advisories before changing dependency versions; do not use `npm audit fix --force` to cross a major version.

The API creates the local database tables on startup. Downloaded PDFs are stored under `storage/orders/`. Configuration is read from `.env` and `frontend/.env.local`; the batch file creates these from their `.example` files without replacing existing settings.

## Search workflow and limitations

Submit a 16-character CNR in the dashboard. The bot opens the official eCourts Services portal, displays its CAPTCHA image, and waits for the user to enter the CAPTCHA before continuing. It does not solve, bypass, or outsource CAPTCHA challenges. A search can take up to five minutes while waiting for user input.

Automation depends on the public portal's current page structure and availability. If the portal changes, a search fails explicitly and the job displays an error. Use the official portal directly if the site asks for additional verification or does not respond.

This project is for local development and GitHub submission only. It does not include deployment configuration. Treat court information and downloaded documents responsibly; only retrieve information made publicly available by the portal.
