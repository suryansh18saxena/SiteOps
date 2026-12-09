#!/usr/bin/env bash
# Start the whole dev stack so other machines (a VM, a phone on the same Wi-Fi) can reach it.
#   ./run-dev.sh [host-ip]        host-ip defaults to this machine's first LAN address
# Then open http://<host-ip>:3000 (use the IP, not localhost, so login cookies work).
set -euo pipefail
cd "$(dirname "$0")"

HOST_IP="${1:-$(hostname -I | awk '{print $1}')}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
API="http://${HOST_IP}:8000"
WEB="http://${HOST_IP}:${FRONTEND_PORT}"

docker compose -f docker-compose.dev.yml up -d
(cd backend && ./venv/bin/python manage.py migrate --noinput)

trap 'kill 0' EXIT
(
  cd backend
  DJANGO_ALLOWED_HOSTS="localhost,127.0.0.1,${HOST_IP}" \
  SITEOPS_PUBLIC_URL="${API}" \
  CORS_ALLOWED_ORIGINS="${WEB},http://localhost:${FRONTEND_PORT}" \
  CSRF_TRUSTED_ORIGINS="${WEB},http://localhost:${FRONTEND_PORT}" \
  ./venv/bin/daphne -b 0.0.0.0 -p 8000 controlplane.asgi:application
) &
# Alert checks and metric pruning run in Celery; -B embeds the scheduler (dev only).
(cd backend && ./venv/bin/celery -A controlplane worker -B --loglevel WARNING --schedule /tmp/siteops-dev-celerybeat) &
(cd frontend && NEXT_PUBLIC_API_BASE="${API}" npx next dev -H 0.0.0.0 -p "${FRONTEND_PORT}") &

echo "SiteOps: open ${WEB}   (API ${API})"
wait
