#!/usr/bin/env bash
# Deploy (or roll back to) a released SiteOps version on this host.
#
#   deploy/deploy.sh <version>        e.g. deploy/deploy.sh 1.4.0   or   sha-3f2a9c1
#   deploy/deploy.sh --rollback       go back to the version deployed before the current one
#
# Run from the directory that holds docker-compose.prod.yml, .env and deploy/ (the CI
# deploy job copies them there). Image names come from .env (SITEOPS_BACKEND_IMAGE,
# SITEOPS_FRONTEND_IMAGE) or from the same variables in the environment, which are then
# saved to .env.
#
# Steps: lock -> back up the database -> pull images -> start the new version and wait
# for every health check -> on failure, start the previous version again. Each run is
# appended to deploy/history.log.
#
# Database migrations run when the new backend starts. An automatic rollback restarts
# the previous code but does not undo migrations; the pre-deploy backup in backups/ is
# there for that (see CICD.md, "Rolling back").
set -euo pipefail
umask 077   # backups and .env edits are readable by the deploy user only

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ENV_FILE=".env"
COMPOSE_FILE="docker-compose.prod.yml"
HISTORY="deploy/history.log"
BACKUP_DIR="${SITEOPS_BACKUP_DIR:-backups}"
BACKUP_KEEP="${SITEOPS_BACKUP_KEEP:-14}"
WAIT_TIMEOUT="${SITEOPS_DEPLOY_TIMEOUT:-300}"

log() { printf '[deploy %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

[ -f "${COMPOSE_FILE}" ] || die "${COMPOSE_FILE} not found in $(pwd)"
[ -f "${ENV_FILE}" ] || die "${ENV_FILE} not found in $(pwd) (copy .env.example and fill it in)"
docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"

compose() { docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" "$@"; }

get_env() { awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "${ENV_FILE}"; }

set_env() {
    local tmp
    tmp="$(mktemp)"
    awk -v k="$1" -v v="$2" '
        index($0, k "=") == 1 { print k "=" v; done = 1; next }
        { print }
        END { if (!done) print k "=" v }
    ' "${ENV_FILE}" > "${tmp}"
    cat "${tmp}" > "${ENV_FILE}"   # keeps the file's owner and permissions
    rm -f "${tmp}"
}

record() { printf '%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "$3" >> "${HISTORY}"; }

# -- arguments --------------------------------------------------------------------------
[ $# -eq 1 ] || die "usage: $0 <version> | --rollback"
CURRENT="$(get_env SITEOPS_VERSION)"
if [ "$1" = "--rollback" ]; then
    [ -f "${HISTORY}" ] || die "no deploy history to roll back from"
    # The newest successful deploy that is not the current version.
    TARGET="$(awk -F'\t' -v cur="${CURRENT}" '$4 == "ok" && $2 != cur { v = $2 } END { print v }' "${HISTORY}")"
    [ -n "${TARGET}" ] || die "no earlier successful version in ${HISTORY}"
else
    TARGET="$1"
fi
[[ "${TARGET}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || die "invalid version: ${TARGET}"

image_re='^[a-z0-9][a-z0-9._/:-]*$'  # registry[:port]/path
for var in SITEOPS_BACKEND_IMAGE SITEOPS_FRONTEND_IMAGE; do
    if [ -n "${!var:-}" ]; then
        [[ "${!var}" =~ ${image_re} ]] || die "invalid ${var}: ${!var}"
        set_env "${var}" "${!var}"
    fi
done
[ -n "$(get_env SITEOPS_BACKEND_IMAGE)" ] || die "set SITEOPS_BACKEND_IMAGE in ${ENV_FILE}"
[ -n "$(get_env SITEOPS_FRONTEND_IMAGE)" ] || die "set SITEOPS_FRONTEND_IMAGE in ${ENV_FILE}"

# -- one deploy at a time ---------------------------------------------------------------
exec 9>"deploy/.deploy.lock"
flock -n 9 || die "another deploy is running"

log "deploying ${TARGET} (currently ${CURRENT:-nothing})"

# -- 1. back up the database ------------------------------------------------------------
mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"
if [ -n "$(compose ps -q --status running postgres 2>/dev/null)" ]; then
    backup="${BACKUP_DIR}/siteops-$(date -u +%Y%m%dT%H%M%SZ)-before-${TARGET}.sql.gz"
    log "backing up database to ${backup}"
    compose exec -T postgres pg_dump -U siteops -d siteops --no-owner | gzip > "${backup}.partial"
    mv "${backup}.partial" "${backup}"
    # Keep the newest BACKUP_KEEP backups.
    find "${BACKUP_DIR}" -maxdepth 1 -name 'siteops-*.sql.gz' -printf '%T@ %p\n' \
        | sort -rn | tail -n +"$((BACKUP_KEEP + 1))" | cut -d' ' -f2- | xargs -r rm -f
else
    log "database not running yet: skipping backup (first install)"
fi

# -- 2. pull, then switch ---------------------------------------------------------------
set_env SITEOPS_VERSION "${TARGET}"
pull_args=(--quiet)
if docker image inspect "$(get_env SITEOPS_BACKEND_IMAGE):${TARGET}" \
        "$(get_env SITEOPS_FRONTEND_IMAGE):${TARGET}" >/dev/null 2>&1; then
    # Already on this host (an earlier deploy, or copied with `docker save | docker load`).
    pull_args+=(--policy missing)
fi
# Only what SiteOps publishes: postgres, redis and caddy stay as they are, so a deploy
# neither restarts the database nor depends on Docker Hub.
pull() {
    local attempt
    for attempt in 1 2 3; do
        if compose pull "${pull_args[@]}" backend worker beat frontend; then return 0; fi
        [ "${attempt}" -eq 3 ] || { log "pull failed, trying again"; sleep $((attempt * 10)); }
    done
    return 1
}
log "pulling images"
if ! pull; then
    set_env SITEOPS_VERSION "${CURRENT}"
    record "${TARGET}" "${CURRENT}" "pull-failed"
    die "could not pull ${TARGET}; nothing was changed"
fi

log "starting ${TARGET} and waiting for health checks (up to ${WAIT_TIMEOUT}s)"
if compose up -d --no-build --remove-orphans --wait --wait-timeout "${WAIT_TIMEOUT}"; then
    record "${TARGET}" "${CURRENT}" "ok"
    # Only SiteOps images (labelled by CI): the host may run other projects too.
    for title in "SiteOps control plane" "SiteOps web app"; do
        docker image prune -f --filter "label=org.opencontainers.image.title=${title}" >/dev/null 2>&1 || true
    done
    log "deployed ${TARGET}"
    exit 0
fi

# -- 3. failed: go back -----------------------------------------------------------------
log "${TARGET} did not become healthy; recent logs:"
compose ps -a || true
compose logs --no-color --tail 80 backend frontend worker beat || true
record "${TARGET}" "${CURRENT}" "failed"

if [ -z "${CURRENT}" ] || [ "${CURRENT}" = "${TARGET}" ]; then
    die "no previous version to roll back to"
fi
log "rolling back to ${CURRENT}"
set_env SITEOPS_VERSION "${CURRENT}"
if compose up -d --no-build --remove-orphans --wait --wait-timeout "${WAIT_TIMEOUT}"; then
    record "${CURRENT}" "${TARGET}" "rollback-ok"
    die "deploy of ${TARGET} failed; ${CURRENT} is running again"
fi
record "${CURRENT}" "${TARGET}" "rollback-failed"
die "deploy of ${TARGET} failed AND rollback to ${CURRENT} is unhealthy: manual action needed"
