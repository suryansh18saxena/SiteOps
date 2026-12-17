# CI/CD

Push to `master` and it goes live:

```
push to master ─► Test ─► Build images ─► Deploy to the server
pull request   ─► Test
```

| Step | What it does |
| --- | --- |
| Test | lint, backend tests on PostgreSQL, agent tests, frontend types and lint |
| Build images | builds and publishes `ghcr.io/<owner>/siteops-{backend,frontend}:sha-<commit>` |
| Deploy | backs up the database, starts the new version, waits for its health checks, then checks `https://<domain>/healthz` |

If any step fails, the site keeps running the version it had. If the new version starts
but is not healthy, `deploy/deploy.sh` starts the previous one again by itself.
Migrations are not undone by that; the backup taken before each deploy is in `backups/`
on the server (the newest 14 are kept).

Only the backend, workers and frontend are replaced. Postgres, Redis and Caddy are not
restarted; to update them, run
`docker compose -f docker-compose.prod.yml pull && docker compose -f docker-compose.prod.yml up -d`
on the server.

## Setup (once)

The server needs SiteOps installed as in [DEPLOYMENT.md](DEPLOYMENT.md), with `.env` in
`/opt/siteops`.

1. Make a key that is used for nothing else, and allow it on the server:

   ```bash
   ssh-keygen -t ed25519 -N '' -C siteops-github-deploy -f ~/.ssh/siteops_deploy
   echo "restrict $(cat ~/.ssh/siteops_deploy.pub)" | ssh root@<server> 'cat >> ~/.ssh/authorized_keys'
   ```

2. Give it to GitHub, with the server's address:

   ```bash
   gh secret set DEPLOY_SSH_KEY < ~/.ssh/siteops_deploy
   gh variable set DEPLOY_HOST --body <server>
   gh variable set SITEOPS_DOMAIN --body <domain>
   ssh-keyscan -t ed25519 <server> | gh variable set DEPLOY_KNOWN_HOSTS
   ```

`DEPLOY_USER` (default `root`) and `DEPLOY_PATH` (default `/opt/siteops`) are optional
variables. Whoever holds the key controls the server: to revoke it, delete its line
(`siteops-github-deploy`) from `authorized_keys`.

## Rolling back

- **GitHub:** Actions → Deploy → Run workflow → enter an earlier version, e.g. `sha-3f2a9c1`.
- **Server:** `cd /opt/siteops && bash deploy/deploy.sh --rollback`
- **Undo a migration too:** restore the backup from before the deploy, then go back:

  ```bash
  cd /opt/siteops
  docker compose -f docker-compose.prod.yml stop backend worker beat
  gunzip -c backups/siteops-<time>-before-<version>.sql.gz | \
    docker compose -f docker-compose.prod.yml exec -T postgres sh -c \
      'dropdb -U siteops siteops && createdb -U siteops siteops && psql -q -U siteops siteops'
  bash deploy/deploy.sh <earlier version>
  ```

## Not part of a deploy

- CodeQL security analysis runs weekly; Dependabot opens update PRs monthly.
- `scripts/ci/e2e.sh` tests the whole production stack on your own machine, worth running
  before large changes:

  ```bash
  docker build -f backend/Dockerfile -t siteops-backend:ci .
  docker build -t siteops-frontend:ci frontend
  SITEOPS_VERSION=ci scripts/ci/e2e.sh
  ```
