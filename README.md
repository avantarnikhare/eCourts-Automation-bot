# eCourts Case Desk

A local-first dashboard for searching publicly available eCourts case information by CNR, extracting case history, and saving linked order PDFs. Searches use the official portal and require the user to enter its CAPTCHA manually; CAPTCHA verification is never bypassed.

## Requirements

- Python 3.14.10 or newer
- Node.js 20+
- Docker Desktop with Docker Compose, or PostgreSQL 16
- Playwright Chromium (installed during backend setup)

## Run locally

The easiest Windows setup is to copy `.env.example` to `.env`, copy `frontend/.env.example` to `frontend/.env.local`, start Docker Desktop, and run `START_LOCAL.bat`. It installs dependencies, starts PostgreSQL, launches the API and dashboard in separate windows, and opens the dashboard.

Manual setup from PowerShell:

```powershell
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env.local
py -3.14 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
backend\.venv\Scripts\python.exe -m playwright install chromium
docker compose up -d db
```

In a backend terminal:

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m app.serve
```

In another terminal:

```powershell
Set-Location frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open <http://localhost:3000>. API health: <http://localhost:8000/api/v1/health>; API docs: <http://localhost:8000/docs>. On Windows, use `python -m app.serve`: it selects the Proactor event loop needed for Playwright subprocesses. Do not start the reloading API with Uvicorn's default Windows event loop.

Set `DATABASE_URL` in `.env` if using a local PostgreSQL service instead of Docker. The `POSTGRES_*` values in `.env.example` are development defaults; use unique credentials outside local development.

## Search and job behavior

- Searches are stored in PostgreSQL before being acknowledged. A database-backed worker claims jobs in FIFO order with row locks; two searches can run at once by default (`MAX_CONCURRENT_SEARCHES=2`, maximum 4).
- PostgreSQL advisory locking prevents duplicate search-worker pools. Run one API instance: the in-memory manual-CAPTCHA answer and challenge image are process-local, so horizontal API scaling requires shared challenge/image storage.
- A repeated CNR is rejected while that CNR already has a queued or active search. Failed jobs can be retried as a new job, preserving their failure history.
- Queue position, elapsed wait, estimated wait, progress, failure category, user-facing reason, and technical diagnostic are available in the dashboard.
- Queued work survives API restarts. A search already using a browser or waiting for CAPTCHA cannot resume after a process restart; it is marked interrupted and can be retried.
- Job and saved-case deletion supports individual and bulk operations. Deleting a saved case also removes its related history/document database rows and attempts to remove its locally stored PDFs.
- Jobs waiting for manual CAPTCHA entry occupy a worker. Keep the dashboard open; enter the six-character CAPTCHA shown from the official portal.

`MAX_CONCURRENT_SEARCHES` defaults to 2 to bound browser memory and portal load. Increase it only on a host with sufficient memory and after validating portal behavior. PostgreSQL pool size and overflow are configurable with `DB_POOL_SIZE` and `DB_MAX_OVERFLOW`.

## Verification

From the repository root in PowerShell:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -c "import sys; print(sys.version); assert sys.version_info >= (3, 14, 10)"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
Pop-Location

Push-Location frontend
npm.cmd run build
Pop-Location
```

The normal unit tests cover CAPTCHA length, job claiming, failure classification, delete request validation, Windows event-loop behavior, and the background failure boundary. The database relationship test is opt-in with `$env:RUN_DATABASE_TESTS = "1"` and uses the configured PostgreSQL database. The real Chromium smoke test is opt-in with `$env:RUN_PLAYWRIGHT_BROWSER_TEST = "1"`.

Live portal searches and CAPTCHA acceptance/rejection require interaction with the public eCourts portal and are not simulated by the unit tests. Validate a real search manually before relying on extracted results.

## Deployment preview

This repository is prepared for a **demo/preview**, not an unattended public production service. Current free-tier offerings are subject to change:

1. **Database — Neon PostgreSQL:** create a PostgreSQL project and configure `DATABASE_URL` using the SQLAlchemy async driver prefix (`postgresql+asyncpg://`). Use a **direct (non-pooled) connection URL**: the worker uses a session-scoped PostgreSQL advisory lock. Neon Free scales compute to zero after inactivity, so the first connection can be slower. Start with `DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=1`.
2. **Backend — Render Docker Web Service:** create a web service using the repository root as the Docker build context and `backend/Dockerfile` as the Dockerfile path. The image pins Python 3.14.10 and installs Playwright Chromium with its system dependencies. Set:
   - `DATABASE_URL` — Neon connection string, with the `postgresql+asyncpg://` prefix
   - `HOST=0.0.0.0`, `RELOAD=false`, and `STORAGE_DIR=/var/data`
   - `CORS_ORIGINS=https://<your-vercel-project>.vercel.app`
   - `MAX_CONCURRENT_SEARCHES=1`, `DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=1`
   - Render supplies `PORT`; the API reads it automatically.
3. **Frontend — Vercel:** import the repository, set the project root to `frontend`, and add `NEXT_PUBLIC_API_BASE_URL=https://<your-render-service>.onrender.com/api/v1`. Deploy and set the exact resulting Vercel origin in the Render `CORS_ORIGINS` value.

The backend Dockerfile is intended for a repository-root build context. Do not deploy the local `.env`, and use provider-managed secrets for database credentials.

### Free-tier limitations

- Render's free web service has 512 MB RAM, sleeps after 15 minutes without inbound traffic (waking can take about a minute), and uses an ephemeral filesystem. Free instances share 750 hours per workspace each month. Chromium may exceed free memory under load; any local CAPTCHA image or downloaded PDF can disappear after sleep, restart, or redeploy. A persistent disk is not available on the free web tier.
- Render's free PostgreSQL service expires after 30 days; use a separate managed Postgres provider such as Neon for persistent database records. Neon Free also sleeps when idle.
- A process restart interrupts an in-progress browser job or manual CAPTCHA session. The job is recorded as interrupted rather than silently completed, and can be retried. Free services are not a reliable always-on job-processing platform.
- The API does not include user authentication or rate limiting. Restrict access or add an authentication layer before exposing it publicly; CORS is not access control.
- For durable order PDFs and dependable processing, use a paid backend with persistent/object storage and sufficient memory, plus a managed PostgreSQL plan.

Provider details: [Render free services](https://render.com/docs/free), [Neon plans](https://neon.com/pricing), [Vercel plans](https://vercel.com/pricing).

## Data and limitations

Case information is retrieved from the public eCourts portal, whose availability and page structure may change. The dashboard is not an authoritative legal record; verify results at the official source. Locally downloaded PDFs are stored under `storage/orders/`, and CAPTCHA images are temporary files under `storage/captchas/`.
