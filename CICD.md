# CI/CD

SiteOps is tested, packaged and deployed by GitHub Actions. Every change goes through the
same pipeline; only `master` and release tags publish images or deploy.

```
pull request ─► lint ─┬─► backend tests (PostgreSQL) ─┐
                      ├─► agent tests (Py 3.10, 3.13) ├─► build images ─► end-to-end test
                      └─► frontend (types, lint, build)┘        of the production stack

push to master ─► (all of the above) ─► publish images ─► deploy to staging
tag v1.2.3     ─► (all of the above) ─► publish images ─► GitHub release
                                                      └─► deploy to production (approval)
```

| Workflow | File | Runs on |
| --- | --- | --- |
| CI/CD | `.github/workflows/ci-cd.yml` | pull requests, pushes to `master`, tags `v*.*.*` |
| Deploy | `.github/workflows/deploy.yml` | called by CI/CD, or by hand (deploy any version, roll back) |
| CodeQL | `.github/workflows/codeql.yml` | pull requests, `master`, weekly |
| Dependabot | `.github/dependabot.yml` | monthly update PRs (pip, npm, Docker, Actions) |

## What each stage checks

| Stage | Checks |
| --- | --- |
| Lint | `ruff` (syntax errors, undefined names, unused imports), ShellCheck on every shell script, actionlint on the workflows, `docker compose config` on the production compose file |
| Backend | every model change has a migration; migrations apply on PostgreSQL 16; `manage.py check --deploy` with production settings fails on any warning; the full test suite on PostgreSQL; `pip-audit` on runtime dependencies |
| Agent | the test suite on Python 3.10 (oldest on supported servers) and 3.13 |
| Frontend | TypeScript, ESLint with zero warnings, `npm audit` on runtime dependencies (high and critical), production build |
| Images | both Dockerfiles built with a layer cache |
| End-to-end | `scripts/ci/e2e.sh` starts `docker-compose.prod.yml` from the images just built (Postgres, Redis, backend, worker, beat, frontend, Caddy) and `scripts/ci/smoke_test.py` drives it over HTTPS with the certificate verified: health check, security headers, installer, static files, login (wrong and right password), CSRF-protected API calls, then a real agent enrolls over a WebSocket through Caddy and reports metrics; finally the service logs must contain no errors |
| Publish | the tested images are pushed to GHCR with an SBOM and build provenance |
| Deploy | see below |

## Image tags

Images are `ghcr.io/<owner>/siteops-backend` and `ghcr.io/<owner>/siteops-frontend`.

| Trigger | Tags | Version deployed |
| --- | --- | --- |
| push to `master` | `sha-<7-char commit>`, `master` | `sha-<commit>` |
| tag `v1.4.0` | `1.4.0`, `1.4`, `latest`, `sha-<commit>` | `1.4.0` |

Deploy by exact version (`1.4.0`, `sha-3f2a9c1`), never `latest`, so a rollback is always
possible.

## How a deploy works

The Deploy workflow connects to the server over SSH and runs `deploy/deploy.sh <version>`:

1. Copies `docker-compose.prod.yml`, `deploy/Caddyfile` and `deploy/deploy.sh` to the server.
2. Takes a lock, so two deploys never overlap.
3. Backs up the database to `backups/siteops-<time>-before-<version>.sql.gz` (keeps 14).
4. Pulls the new images. If the pull fails, nothing changes.
5. Starts the new version and waits for every health check (5 minutes at most).
6. If anything is unhealthy, prints the logs and starts the previous version again.
7. Appends the result to `deploy/history.log` on the server.
8. From GitHub, checks `https://<domain>/healthz` until it answers.

Database migrations run when the new backend starts. An automatic rollback restarts the
previous code but does not undo migrations; to undo one, restore the backup taken in
step 3 (see "Rolling back").

## One-time setup

### 1. Repository

1. Settings → Actions → General → Workflow permissions: leave "Read repository contents"
   (each job asks for what it needs).
2. Settings → Branches → add a rule for `master`: require a pull request, and require
   these status checks: `Lint (Python, shell, workflows, compose)`,
   `Backend (tests on PostgreSQL, migrations, deploy checks)`, `Agent (Python 3.10)`,
   `Agent (Python 3.13)`, `Frontend (types, lint, build)`, `Build images + end-to-end test`.
3. After the first push to `master`, open the two packages under your profile →
   Packages and, under "Manage Actions access", check that this repository has access.
   Make them public if customers will pull them without a token.

### 2. Each server (staging and production)

```bash
# as root: Docker with the compose plugin, and a deploy user that may use it
curl -fsSL https://get.docker.com | sh
useradd -m -s /bin/bash deploy && usermod -aG docker deploy
install -d -o deploy -g deploy /opt/siteops

# as deploy: the configuration that never leaves the server
cd /opt/siteops
# copy .env.example from the repository to .env, fill in SITEOPS_DOMAIN, ACME_EMAIL,
# DJANGO_SECRET_KEY and POSTGRES_PASSWORD, then:
chmod 600 .env

# an SSH key used only by GitHub Actions
ssh-keygen -t ed25519 -N '' -f ~/gha_deploy -C github-actions-deploy
cat ~/gha_deploy.pub >> ~/.ssh/authorized_keys
cat ~/gha_deploy            # -> secret DEPLOY_SSH_KEY, then delete both files
```

Point the domain's DNS at the server and open ports 80 and 443. Membership of the
`docker` group is root-equivalent on that machine, so use a server dedicated to SiteOps.

After the first deploy, create the first admin:

```bash
docker compose -f docker-compose.prod.yml exec backend python manage.py createsuperuser
```

### 3. GitHub environments

Settings → Environments → create `staging` and `production`.

| Name | Kind | Value |
| --- | --- | --- |
| `DEPLOY_HOST` | variable | server hostname or IP |
| `DEPLOY_USER` | variable | `deploy` |
| `DEPLOY_PATH` | variable | `/opt/siteops` (the default) |
| `DEPLOY_PORT` | variable | SSH port, if not 22 |
| `SITEOPS_DOMAIN` | variable | the public domain, e.g. `ops.example.com` |
| `DEPLOY_SSH_KEY` | secret | the private key from step 2 |
| `DEPLOY_KNOWN_HOSTS` | secret | output of `ssh-keyscan -p <port> <host>`, checked against the server's real host key |

For `production`, add yourself under "Required reviewers" so every release waits for an
approval, and limit "Deployment branches and tags" to tags matching `v*`.

Then switch the automatic deploys on, under Settings → Secrets and variables → Actions →
Variables (repository level):

| Variable | Effect |
| --- | --- |
| `STAGING_ENABLED` = `true` | every push to `master` deploys to staging |
| `PRODUCTION_ENABLED` = `true` | every release tag deploys to production |

Until then the pipeline still tests and publishes; it just does not deploy.

## Releasing

```bash
git checkout master && git pull
git tag -a v1.4.0 -m "SiteOps 1.4.0"
git push origin v1.4.0
```

The pipeline tests the tag, publishes `1.4.0`, creates the GitHub release with generated
notes, and waits for approval before deploying to production.

## Rolling back

- **From GitHub:** Actions → Deploy → Run workflow → pick the environment and enter the
  previous version (e.g. `1.3.2`). The deploy history is under Actions → Deploy and in
  `deploy/history.log` on the server.
- **On the server:** `cd /opt/siteops && deploy/deploy.sh --rollback` goes back to the
  last version that deployed successfully before the current one.
- **If a migration must be undone:** stop the app, restore the backup taken before the
  bad deploy, then deploy the old version:

  ```bash
  cd /opt/siteops
  docker compose -f docker-compose.prod.yml stop backend worker beat
  gunzip -c backups/siteops-<time>-before-1.4.0.sql.gz | \
    docker compose -f docker-compose.prod.yml exec -T postgres sh -c \
      'dropdb -U siteops siteops && createdb -U siteops siteops && psql -q -U siteops siteops'
  deploy/deploy.sh 1.3.2
  ```

These pre-deploy backups are not a backup plan: keep the scheduled off-site backups from
DEPLOYMENT.md.

## Running the checks locally

```bash
backend/venv/bin/pip install -r backend/requirements-dev.txt
backend/venv/bin/ruff check .
cd backend && ./venv/bin/pytest && cd ..

docker build -f backend/Dockerfile -t siteops-backend:ci .
docker build -t siteops-frontend:ci frontend
SITEOPS_VERSION=ci scripts/ci/e2e.sh        # E2E_KEEP=1 leaves the stack running
```
