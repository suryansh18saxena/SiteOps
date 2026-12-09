# SiteOps control plane (Django + Channels). Build from the repository root:
#   docker build -f backend/Dockerfile .
# (the image also carries agent/, which the control plane serves at /install.sh and /agent/*)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN useradd --system --create-home --uid 10001 siteops

WORKDIR /app/backend
COPY backend/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY backend/ /app/backend/
COPY agent/install.sh agent/main.py agent/requirements.txt /app/agent/

ENV DJANGO_SETTINGS_MODULE=controlplane.settings \
    SITEOPS_AGENT_SOURCE_DIR=/app/agent \
    DJANGO_STATIC_ROOT=/app/staticfiles

RUN mkdir -p /app/staticfiles /app/run \
    && chown -R siteops:siteops /app/staticfiles /app/run \
    && chmod +x /app/backend/docker-entrypoint.sh

USER siteops
EXPOSE 8000
ENTRYPOINT ["/app/backend/docker-entrypoint.sh"]
CMD ["web"]
