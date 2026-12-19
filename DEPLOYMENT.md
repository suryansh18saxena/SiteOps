# Deploying SiteOps

One machine, Docker Compose, automatic HTTPS. Everything is served from a single
origin (`https://<your domain>`): the web app, the API, and the WebSockets used by
browsers and agents.

```
internet ── 443 ── caddy ──┬── /api /ws /admin /install.sh /agent /healthz ── backend (daphne, 1 process)
                           ├── /static ── files collected by backend
                           └── everything else ── frontend (Next.js)
                 backend / worker / beat ── postgres, redis
```

## Requirements

- A Linux host with Docker Engine and the Compose plugin; 2 vCPU / 2 GB RAM is enough
  for a few dozen servers.
- A DNS name pointing at the host, and ports 80 and 443 open (Let's Encrypt).
- Managed servers only need **outbound** HTTPS to this host. Nothing is opened on them.

## First install

```bash
cp .env.example .env
# fill in SITEOPS_DOMAIN, ACME_EMAIL, DJANGO_SECRET_KEY, POSTGRES_PASSWORD
chmod 600 .env

docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec backend python manage.py createsuperuser
```

Open `https://<your domain>`, sign in, then **Servers → Add server** and run the
install command it shows on the machine you want to manage.

The stack refuses to start with a missing or default secret, `DEBUG` on, or without
a public `https://` URL, rather than running insecurely.

### Users and workspaces

SiteOps is multi-tenant. Every account belongs to exactly one **workspace**, and
workspaces are completely separate: servers, sites, metrics, alerts, push
notifications, the audit log, terminal recordings and users of one workspace are
invisible to every other.

**Sign-up is open by default**: anyone who can reach the site can create their own
workspace (and becomes its admin) from the sign-up page, limited to
`SITEOPS_SIGNUP_THROTTLE` (default `5/hour`) per client IP. No e-mail verification
is done. To run a private instance, set `SITEOPS_ALLOW_SIGNUP=false` in `.env` and
restart the backend; existing workspaces and users keep working.

`createsuperuser` makes an **admin** in the oldest workspace (on an install upgraded
from a single-tenant version, that is `theangaarlabs`, which holds all the data that
existed before; on a brand-new install it is the empty `theangaarlabs` workspace
created by the migrations). The Django admin (`/admin/`) shows every workspace and is
for superusers only. After that, manage accounts in the app:
**Users** (admins only) to add people to *your* workspace, set their role (`admin` or
read-only `viewer`), reset a password or a lost two-factor device, and deactivate or
delete accounts. Usernames are global (and case-insensitive), so a name taken in one
workspace can't be used in another.
Everyone sets their own password and two-factor authentication under **Settings**.
Every admin should turn two-factor on: an admin session can open a root shell on
every server of the workspace.

### Adding a server that is already in use

**Servers → Add server**, then paste the one command it shows on that server. It
installs what is missing (Python, Docker Compose, or Docker itself when the server has no
container runtime), never restarts or changes running containers, and ends once the
agent is connected. Every running container then shows up under **Sites**, with
metrics, logs and all actions, without labels or compose changes.

- Hide a container from SiteOps with the label `siteops.managed=false`. To list only
  containers labelled `siteops.managed=true` instead, add `SITEOPS_MANAGED_ONLY=1` to
  `/etc/siteops-agent/agent.env` and restart `siteops-agent`.
- A new container without an `always`/`unless-stopped` restart policy appears after 30
  seconds, so short jobs such as migrations are not reported as stopped sites.
- **Redeploy** reuses the project's own compose and env files. It pulls registry images;
  images built on the server are started as they are, so build first to ship new code.
  It refuses, without touching anything, if a compose variable is not set on the server.
- **Rollback** needs an image that uses the tag, e.g. `image: app:${IMAGE_TAG:-latest}`.
- **Reload nginx** applies to the nginx container publishing port 80/443, otherwise to
  nginx on the host.
- To update an agent, get a **New install command** on the server's page and run it.

### Website and certificate checks

Give a site a public domain (site page → *Website monitoring*, or the container label
`siteops.domain=app.example.com`). SiteOps then requests `https://<domain>/` every two
minutes and checks the certificate hourly, raising an alert when the site stops
answering or the certificate has 14 days or fewer left.

### Push notifications (optional)

Generate a VAPID key pair (`npx web-push generate-vapid-keys`), put both keys and a
contact e-mail in `.env`, then `docker compose -f docker-compose.prod.yml up -d`.
Each person then enables notifications on their own device under **Settings**.
Open alerts are always listed on the **Alerts** page, with or without push.

## Upgrading

If this install builds its own images:

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

If it runs released images from the registry (set `SITEOPS_BACKEND_IMAGE` and
`SITEOPS_FRONTEND_IMAGE` in `.env`), use the deploy script. It backs up the database,
pulls the version, waits for every health check and starts the previous version again
if the new one does not come up:

```bash
deploy/deploy.sh sha-3f2a9c1  # upgrade to a published version
deploy/deploy.sh --rollback   # back to the version before the current one
```

The CI/CD pipeline runs the same script over SSH; see [CICD.md](CICD.md).

Database migrations run automatically when `backend` starts. Agents reconnect on
their own within a minute.

Upgrading from a single-tenant version moves every existing user, server, alert,
audit entry and terminal recording into one workspace named `theangaarlabs`
(an admin of it can rename it). Nothing else changes for existing users.

## Backups

Everything worth keeping is in Postgres (servers, sites, audit log, terminal
recordings, dashboards, users).

```bash
# backup
docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_dump -U siteops -Fc siteops > siteops-$(date +%F).dump

# restore into a fresh stack
docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_restore -U siteops -d siteops --clean --if-exists < siteops-2026-01-01.dump
```

Run the backup from cron and copy the file off the machine. Also keep a copy of
`.env`: a restored database is only useful with the same `DJANGO_SECRET_KEY`
(sessions and 2FA setup), and agents authenticate against token hashes stored in the
database, so a restore brings every enrolled server back without re-installing.

## Operating notes

- **Health:** `GET /healthz` returns 200 only when Postgres and Redis both answer.
  Point your uptime monitor at it.
- **Logs:** `docker compose -f docker-compose.prod.yml logs -f backend worker`
  (rotated at 5 × 20 MB per service).
- **Keep `backend` at one replica.** Live agent connections are held in that
  process's memory, so a second replica would not be able to reach agents connected
  to the first. `worker` can be scaled; `beat` must stay at exactly one.
- **Restarting `backend`** drops every agent and browser WebSocket; agents reconnect
  with backoff and open terminals are closed (their recordings are kept).
- **Metric history** is kept for `METRICS_RETENTION_DAYS` (default 7). At the default
  15 s heartbeat that is about 40,000 rows per server, plus the same per site.
- **Removing an agent from a server:** `systemctl disable --now siteops-agent`, then
  delete `/opt/siteops-agent`, `/etc/siteops-agent`, `/var/lib/siteops-agent` and
  `/etc/systemd/system/siteops-agent.service`.

## Settings reference

| Variable | Default | Purpose |
|---|---|---|
| `SITEOPS_DOMAIN` | required | Public hostname |
| `ACME_EMAIL` | required | Let's Encrypt contact |
| `DJANGO_SECRET_KEY` | required | Signing key, at least 32 characters |
| `POSTGRES_PASSWORD` | required | Database password |
| `WEBPUSH_VAPID_*` | empty | Web Push keys; push is off when empty |
| `METRICS_RETENTION_DAYS` | `7` | Metric history kept |
| `SITEOPS_SESSION_HOURS` | `72` | Login session lifetime |
| `SITEOPS_AUTH_THROTTLE` | `20/min` | Rate limit on login, re-auth and 2FA verify |
| `SITEOPS_ALLOW_SIGNUP` | `true` | Public sign-up (anyone can create a workspace); `false` closes it |
| `SITEOPS_SIGNUP_THROTTLE` | `5/hour` | Sign-up attempts per client IP (rejected attempts count too) |
| `SITEOPS_ALLOW_PRIVATE_CHECKS` | `false` | Let website and certificate checks reach private/loopback addresses. Keep `false` while sign-up is open: otherwise any workspace can make SiteOps probe its own network |
| `SITEOPS_LOG_LEVEL` | `INFO` | Log verbosity |

`SITEOPS_SESSION_HOURS` and `SITEOPS_AUTH_THROTTLE` are not passed through by default; add them under `x-backend.environment` in
`docker-compose.prod.yml` to change them.
