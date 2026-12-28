# SiteOps

[![CI/CD](https://github.com/suryansh18saxena/SiteOps/actions/workflows/ci-cd.yml/badge.svg?branch=master)](https://github.com/suryansh18saxena/SiteOps/actions/workflows/ci-cd.yml)

Monitor and manage your servers and the Docker sites on them, from your phone or laptop.

SiteOps puts a small agent on each server. The agent reports health every 15 seconds and
runs a short, fixed list of actions when you ask. Instead of opening a laptop and SSHing in
for a two-minute fix, you open SiteOps, see what is wrong and fix it from the browser.

Live instance: **https://siteops.myddns.me**

## What you can do

- **See** CPU, memory, disk, load, network and disk I/O for every server, plus CPU, memory
  and network for every container, with 7 days of history on a dashboard you arrange yourself.
- **Act** on any site: restart, redeploy, roll back, reload nginx, tail live logs or open a
  recorded terminal.
- **Hear about problems first:** push notifications when a server goes quiet, a container
  stops or fails its health check, CPU, memory or disk reaches 90%, a website stops
  answering, or a certificate has 14 days or less left.
- **Account for everything:** an append-only audit log of every sign-in and action, and a
  recording of every terminal session.
- **Run it for many teams:** anyone can sign up and create a workspace. Each workspace has
  its own admins and viewers and sees only its own servers, sites, alerts and people.

## How it works

```mermaid
flowchart LR
    Browser["Phone or laptop<br/>(Next.js web app)"] -->|HTTPS + WebSocket| Caddy
    subgraph CP["SiteOps server (Docker Compose)"]
        Caddy["Caddy<br/>HTTPS entry point"] --> Web["Next.js<br/>frontend"]
        Caddy --> API["Django backend<br/>API, permissions, agent hub"]
        API --> PG[("PostgreSQL")]
        API --> Redis[("Redis")]
        Worker["Celery worker + scheduler<br/>checks and alerts"] --> Redis
        Worker --> PG
    end
    subgraph Server["Any managed server"]
        Agent["SiteOps agent<br/>(systemd service)"] --> Docker["Docker containers<br/>(your sites)"]
    end
    Agent -->|"outbound WebSocket, every 15 s"| Caddy
```

The agent always **dials out** to SiteOps, so nothing is opened on the managed server and it
works behind NAT. The browser never talks to a server directly: every request goes through
the backend, which checks the user's workspace, role and, for risky actions, a recent
password confirmation, before it sends the command down the agent's connection.

Adding a server takes one command: **Servers → Add server** shows an install command with a
single-use key. Run it on the server; the agent installs itself as a service, exchanges the
key for its own credential, and every running container shows up under **Sites**. Running
containers are not restarted or changed.

## Tech stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js 16, React 19, TypeScript, Tailwind CSS 4, Recharts, React Grid Layout, xterm.js |
| Backend | Django 6.1, Django REST Framework, Django Channels (Daphne), Celery |
| Data | PostgreSQL 16, Redis 7 |
| Agent | Python with `websockets`, `docker` and `psutil` |
| Hosting | Docker Compose, Caddy (automatic HTTPS) |
| Delivery | GitHub Actions, GitHub Container Registry, CodeQL, Dependabot |

## Repository layout

```
backend/      Django control plane: one app per feature
  accounts/     users, sign-up, workspaces, 2FA, roles, password re-check
  servers/      servers, enrolment, agent WebSocket hub, metric history
  sitesapp/     sites (containers), auto-discovery, dashboard API
  actions/      restart, redeploy, nginx reload, rollback
  alerts/       scheduled checks, alerts, Web Push
  audit/        append-only audit log
  logstream/    live log tail over WebSocket
  terminal/     recorded browser terminal
  dashboards/   saved per-user dashboard layouts
frontend/     Next.js app: landing page, sign-up, dashboard and every screen
agent/        the agent that runs on each managed server, plus install.sh
deploy/       Caddy config, deploy and rollback script
scripts/ci/   end-to-end smoke test of the production stack
```

## Quick start (local development)

Requirements: Docker, Python 3.13 and Node.js 22.

```bash
# Backend dependencies (once)
python3.13 -m venv backend/venv
backend/venv/bin/pip install -r backend/requirements-dev.txt

# Frontend dependencies (once)
(cd frontend && npm install)

# Create your first admin (once; it joins the default workspace)
docker compose -f docker-compose.dev.yml up -d
(cd backend && ./venv/bin/python manage.py migrate && ./venv/bin/python manage.py createsuperuser)

# Start everything: Postgres, Redis, the API, the Celery worker and the web app
./run-dev.sh
```

`run-dev.sh` prints the address to open (`http://<your-LAN-IP>:3000`). Use that address, not
`localhost`, so sign-in cookies work and other devices on your network, such as a phone or a
test VM, can reach it. You can also create a new workspace from the **Sign up** page instead
of using `createsuperuser`.

To try the agent, add a server in the app and run its install command on a Linux machine or
VM with Docker and systemd.

## Deploying

The production stack is one Compose file with seven services: Caddy, frontend, backend,
worker, scheduler, PostgreSQL and Redis.

```bash
cp .env.example .env      # set SITEOPS_DOMAIN, ACME_EMAIL, DJANGO_SECRET_KEY, POSTGRES_PASSWORD
chmod 600 .env
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec backend python manage.py createsuperuser
```

The stack refuses to start with a missing or default secret, debug mode on, or without a
public `https://` address. See [DEPLOYMENT.md](DEPLOYMENT.md) for requirements, upgrades,
backups and operating notes.

Every push to `master` is tested, built and deployed automatically. The database is backed
up first, and the previous version comes back by itself if the new one is unhealthy. See
[CICD.md](CICD.md).

### Main settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `SITEOPS_DOMAIN` | required | Public hostname |
| `DJANGO_SECRET_KEY` | required | Signing key, at least 32 characters |
| `POSTGRES_PASSWORD` | required | Database password |
| `SITEOPS_ALLOW_SIGNUP` | `true` | Public sign-up; `false` makes the instance private |
| `SITEOPS_SIGNUP_THROTTLE` | `5/hour` | Sign-up attempts per IP address |
| `METRICS_RETENTION_DAYS` | `7` | How long metric history is kept |
| `WEBPUSH_VAPID_*` | empty | Web Push keys; push notifications are off when empty |

The full list is in [DEPLOYMENT.md](DEPLOYMENT.md#settings-reference).

## Security

SiteOps can open a root shell on the servers it manages, so access is guarded in layers:

- **Sign-in:** optional two-factor codes; 5 wrong passwords for a username from one address
  block further tries for an hour, and sign-in is rate-limited.
- **Roles:** admins can act, viewers can only look.
- **Password re-check:** restart, redeploy, rollback, terminal and server removal ask for the
  password or a 2FA code if the last one was entered more than 5 minutes ago.
- **Workspaces:** every query, WebSocket and notification is limited to the user's workspace.
  Another workspace's server or site does not exist for you (404).
- **Agents:** each agent has its own credential, stored only as a hash. It runs only the
  allowlisted commands, never through a shell, and checks every container name it receives.
- **Outbound checks:** website and certificate checks refuse domains that point to private
  or reserved addresses.
- **Record:** an append-only audit log, plus a recording of every terminal session.

## Tests

```bash
cd backend && ./venv/bin/pytest                       # control plane
cd agent && ../backend/venv/bin/python -m pytest      # agent (uses the backend venv's pytest)
cd frontend && npm run typecheck && npx eslint        # frontend types and lint
backend/venv/bin/ruff check .                         # Python lint, from the repo root
```

CI runs the backend suite on PostgreSQL. To do the same locally, start the dev database and
run `SITEOPS_TEST_DATABASE=postgres ./venv/bin/pytest` in `backend/`.

To test the whole production stack end to end (needs Docker):

```bash
docker build -f backend/Dockerfile -t siteops-backend:ci .
docker build -t siteops-frontend:ci frontend
SITEOPS_VERSION=ci scripts/ci/e2e.sh
```

## Documentation

| Document | Covers |
| --- | --- |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Installing, users and workspaces, adding servers, upgrades, backups, settings |
| [CICD.md](CICD.md) | The pipeline, one-time setup and rolling back |
| [CONTRACTS.md](CONTRACTS.md) | Internal API and agent protocol, for contributors |
| `SiteOps-Project-Brief.pdf` | The original product brief |
