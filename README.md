# SiteOps

Mobile control center for monitoring and managing any number of servers. See
`SiteOps-Project-Brief.pdf` for the product brief and `CONTRACTS.md` for the
shared interfaces between features.

## Production

`docker-compose.prod.yml` runs the whole stack (Postgres, Redis, API/WebSocket server,
Celery worker + scheduler, web app, HTTPS reverse proxy). See [DEPLOYMENT.md](DEPLOYMENT.md).

## CI/CD

GitHub Actions tests every pull request, builds the Docker images, runs the whole
production stack end to end, publishes images to GHCR from `master` and release tags,
and deploys to staging/production over SSH with automatic rollback. See [CICD.md](CICD.md).

## Dev setup

`./run-dev.sh` starts everything below in one go (plus the Celery worker that runs the
alert checks). Or by hand:

```bash
# 1. Postgres + Redis
docker compose -f docker-compose.dev.yml up -d

# 2. Backend (Django)
cd backend
./venv/bin/python manage.py runserver   # http://localhost:8000

# 3. Alert checks + metric pruning (Celery worker with embedded scheduler)
cd backend
./venv/bin/celery -A controlplane worker -B

# 4. Frontend (Next.js)
cd frontend
npm run dev   # http://localhost:3000
```

Backend deps are in `backend/requirements.txt` (runtime) and `backend/requirements-dev.txt`
(adds pytest, ruff, pip-audit); install the dev file into `backend/venv`:
`./venv/bin/pip install -r requirements-dev.txt`. Agent deps are in `agent/requirements.txt`.

## Tests

```bash
cd backend && ./venv/bin/pytest          # control plane
cd agent && ../backend/venv/bin/python -m pytest  # agent (pytest lives in the backend venv)
cd frontend && npm run typecheck && npx eslint
backend/venv/bin/ruff check .            # lint (from the repo root)

# The whole production stack, end to end (needs Docker; what CI runs):
docker build -f backend/Dockerfile -t siteops-backend:ci .
docker build -t siteops-frontend:ci frontend
SITEOPS_VERSION=ci scripts/ci/e2e.sh
```

CI runs the backend tests on PostgreSQL. To do the same locally, start the dev database
and run `SITEOPS_TEST_DATABASE=postgres ./venv/bin/pytest` in `backend/`.
