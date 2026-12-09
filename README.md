# SiteOps

Mobile control center for monitoring and managing any number of servers. See
`SiteOps-Project-Brief.pdf` for the product brief and `CONTRACTS.md` for the
shared interfaces between features.

## Production

`docker-compose.prod.yml` runs the whole stack (Postgres, Redis, API/WebSocket server,
Celery worker + scheduler, web app, HTTPS reverse proxy). See [DEPLOYMENT.md](DEPLOYMENT.md).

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

Backend deps are in `backend/requirements.txt` (installed into `backend/venv`).
Agent deps are in `agent/requirements.txt`.

## Tests

```bash
cd backend && ./venv/bin/pytest          # control plane
cd agent && ../backend/venv/bin/python -m pytest  # agent (pytest lives in the backend venv)
cd frontend && npx tsc --noEmit && npx eslint
```
