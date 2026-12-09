#!/bin/sh
# Container entrypoint: `web` (ASGI server), `worker` (Celery), `beat` (Celery scheduler),
# or any other command, which is run as given (e.g. `python manage.py createsuperuser`).
set -eu

case "${1:-web}" in
    web)
        python manage.py migrate --noinput
        python manage.py collectstatic --noinput
        # ONE process on purpose: live agent connections are held in this process's
        # memory (servers.agent_registry), so commands must be served by the same
        # process the agents are connected to. Do not run several replicas of `web`.
        exec daphne --proxy-headers -b 0.0.0.0 -p 8000 \
            --websocket_timeout -1 --ping-interval 20 --ping-timeout 30 \
            controlplane.asgi:application
        ;;
    worker)
        exec celery -A controlplane worker --loglevel "${SITEOPS_LOG_LEVEL:-INFO}" --concurrency "${CELERY_CONCURRENCY:-2}"
        ;;
    beat)
        # Exactly one beat instance, or every scheduled check runs twice.
        exec celery -A controlplane beat --loglevel "${SITEOPS_LOG_LEVEL:-INFO}" --schedule /app/run/celerybeat-schedule
        ;;
    *)
        exec "$@"
        ;;
esac
