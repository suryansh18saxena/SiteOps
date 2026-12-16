#!/usr/bin/env bash
# End-to-end test of the production stack (docker-compose.prod.yml) from images that are
# already built: starts Postgres, Redis, backend, worker, beat, frontend and Caddy with a
# throwaway configuration on https://localhost:<port>, creates an admin, then runs
# scripts/ci/smoke_test.py (browser-style API checks + a real agent enrolling through
# the proxy). Everything is removed afterwards, including volumes.
#
#   SITEOPS_BACKEND_IMAGE=siteops-backend SITEOPS_FRONTEND_IMAGE=siteops-frontend \
#   SITEOPS_VERSION=latest scripts/ci/e2e.sh
#
# Optional: E2E_HTTPS_PORT (8443), E2E_HTTP_PORT (8080), E2E_PROJECT (siteops-e2e),
# E2E_KEEP=1 to leave the stack running for debugging, E2E_SKIP_AGENT=1.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT="${E2E_PROJECT:-siteops-e2e}"
HTTPS_PORT="${E2E_HTTPS_PORT:-8443}"
HTTP_PORT="${E2E_HTTP_PORT:-8080}"
WORK="$(mktemp -d)"
AGENT_NAME="${PROJECT}-agent"
ADMIN_USER="e2e-admin"

random() { python3 -c 'import secrets, sys; print(secrets.token_urlsafe(int(sys.argv[1])))' "$1"; }
ADMIN_PASSWORD="$(random 24)"

cat > "${WORK}/.env" <<EOF
SITEOPS_DOMAIN=localhost
ACME_EMAIL=ci@example.com
DJANGO_SECRET_KEY=$(random 64)
POSTGRES_PASSWORD=$(random 32)
SITEOPS_BACKEND_IMAGE=${SITEOPS_BACKEND_IMAGE:-siteops-backend}
SITEOPS_FRONTEND_IMAGE=${SITEOPS_FRONTEND_IMAGE:-siteops-frontend}
SITEOPS_VERSION=${SITEOPS_VERSION:-latest}
SITEOPS_HTTPS_PORT=${HTTPS_PORT}
SITEOPS_HTTP_PORT=${HTTP_PORT}
EOF

compose() {
    docker compose -p "${PROJECT}" -f "${ROOT}/docker-compose.prod.yml" --env-file "${WORK}/.env" "$@"
}

cleanup() {
    status=$?
    if [ "${status}" -ne 0 ]; then
        echo "::group::stack state after failure"
        compose ps -a || true
        compose logs --no-color --tail 150 || true
        docker logs --tail 100 "${AGENT_NAME}" 2>&1 || true
        echo "::endgroup::"
    fi
    if [ "${E2E_KEEP:-0}" = "1" ]; then
        echo "E2E_KEEP=1: stack left running (project ${PROJECT}, env ${WORK}/.env)"
        return
    fi
    docker rm -f "${AGENT_NAME}" "${AGENT_NAME}-existing-app" >/dev/null 2>&1 || true
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf "${WORK}"
}
trap cleanup EXIT

echo "--- starting production stack (${PROJECT})"
compose up -d --no-build --wait --wait-timeout 300

echo "--- checking every service is up"
for service in postgres redis backend worker beat frontend caddy; do
    state="$(compose ps --format '{{.State}}' "${service}")"
    [ "${state}" = "running" ] || { echo "service ${service} is ${state:-missing}"; exit 1; }
done

echo "--- creating admin user"
compose exec -T -e DJANGO_SUPERUSER_PASSWORD="${ADMIN_PASSWORD}" backend \
    python manage.py createsuperuser --noinput --username "${ADMIN_USER}" --email e2e@example.com

echo "--- fetching Caddy's local CA so TLS is verified, not skipped"
for _ in $(seq 1 30); do
    if compose cp caddy:/data/caddy/pki/authorities/local/root.crt "${WORK}/ca.crt" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
[ -s "${WORK}/ca.crt" ] || { echo "Caddy local CA not found"; exit 1; }

agent_args=()
if [ "${E2E_SKIP_AGENT:-0}" != "1" ]; then
    # The agent shares Caddy's network namespace, so wss://localhost reaches the proxy
    # on 443 with the certificate issued for "localhost": the same path a real server uses.
    agent_args=(
        --agent-network "container:$(compose ps -q caddy)"
        --agent-url "https://localhost"
        --agent-dir "${ROOT}/agent"
        --agent-name "${AGENT_NAME}"
    )
fi

echo "--- running smoke test"
E2E_ADMIN_PASSWORD="${ADMIN_PASSWORD}" python3 "${ROOT}/scripts/ci/smoke_test.py" \
    --base-url "https://localhost:${HTTPS_PORT}" \
    --cafile "${WORK}/ca.crt" \
    --username "${ADMIN_USER}" \
    "${agent_args[@]}"

echo "--- checking the backend logged no errors"
if compose logs --no-color backend worker beat | grep -E '\b(ERROR|CRITICAL)\b|Traceback'; then
    echo "errors found in service logs"
    exit 1
fi
