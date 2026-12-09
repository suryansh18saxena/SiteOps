#!/usr/bin/env bash
#
# SiteOps agent installer.
#
#   sudo ./install.sh <control-plane-url> <enrollment-token>
#
#   <control-plane-url>   ws(s):// URL of the control plane's agent WebSocket
#                         endpoint. http(s):// is accepted and converted.
#   <enrollment-token>    the single-use token shown by "Add Server". May also be
#                         passed as SITEOPS_ENROLLMENT_TOKEN in the environment
#                         (keeps it out of the process list / shell history).
#
# What it does: copies the agent to /opt/siteops-agent, creates a virtualenv there,
# installs requirements.txt, writes /etc/siteops-agent/agent.env (root-only) and a
# systemd unit, then enables and starts the service.
#
# The agent needs root: it talks to the Docker socket, reloads nginx and backs the
# emergency terminal.
#
# Optional environment:
#   SITEOPS_AGENT_SOURCE_URL   base URL to download main.py / requirements.txt from
#                              when they are not next to this script (e.g. when
#                              the script itself was piped from curl).

set -euo pipefail
umask 022

INSTALL_DIR="/opt/siteops-agent"
CONFIG_DIR="/etc/siteops-agent"
STATE_DIR="/var/lib/siteops-agent"
ENV_FILE="${CONFIG_DIR}/agent.env"
SERVICE_NAME="siteops-agent"
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

die() {
    printf 'install.sh: error: %s\n' "$*" >&2
    exit 1
}

info() {
    printf '==> %s\n' "$*"
}

usage() {
    printf 'usage: %s <control-plane-url> <enrollment-token>\n' "${0##*/}" >&2
    exit 2
}

# --- arguments -------------------------------------------------------------

CONTROL_PLANE_URL="${1:-${SITEOPS_URL:-}}"
ENROLLMENT_TOKEN="${2:-${SITEOPS_ENROLLMENT_TOKEN:-}}"

if [ -z "${CONTROL_PLANE_URL}" ] || [ -z "${ENROLLMENT_TOKEN}" ]; then
    usage
fi

case "${CONTROL_PLANE_URL}" in
    https://*) CONTROL_PLANE_URL="wss://${CONTROL_PLANE_URL#https://}" ;;
    http://*)  CONTROL_PLANE_URL="ws://${CONTROL_PLANE_URL#http://}" ;;
esac

# Both values are written into a systemd EnvironmentFile, so only accept
# characters that can never be misread there (no whitespace, quotes, backslashes,
# '$' or '#', no newlines).
url_re='^wss?://[A-Za-z0-9._~:/?@!&()*+,;=%-]+$'
token_re='^[A-Za-z0-9._~+/=-]+$'

if ! [[ "${CONTROL_PLANE_URL}" =~ ${url_re} ]]; then
    die "control-plane URL must be a ws://, wss://, http:// or https:// URL without spaces or quotes"
fi
if ! [[ "${ENROLLMENT_TOKEN}" =~ ${token_re} ]]; then
    die "enrollment token contains unexpected characters"
fi
case "${CONTROL_PLANE_URL}" in
    ws://*) printf 'install.sh: warning: %s is not TLS; tokens and terminal I/O will travel in clear text\n' \
                "${CONTROL_PLANE_URL}" >&2 ;;
esac

# --- preflight -------------------------------------------------------------

if [ "$(id -u)" -ne 0 ]; then
    die "must be run as root (try: sudo $0 ...)"
fi

command -v systemctl >/dev/null 2>&1 || die "systemd (systemctl) is required"
command -v python3 >/dev/null 2>&1 || die "python3 is required"

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "python 3.9 or newer is required"
python3 -c 'import venv, ensurepip' 2>/dev/null \
    || die "python3 venv support is missing (Debian/Ubuntu: apt-get install python3-venv)"

if ! command -v docker >/dev/null 2>&1; then
    printf 'install.sh: warning: docker not found; the agent will keep retrying until it is installed\n' >&2
fi

# --- locate the agent sources ----------------------------------------------

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
fi

WORK_DIR="$(mktemp -d)"
cleanup() {
    rm -rf -- "${WORK_DIR}"
}
trap cleanup EXIT

if [ -n "${SCRIPT_DIR}" ] && [ -f "${SCRIPT_DIR}/main.py" ] && [ -f "${SCRIPT_DIR}/requirements.txt" ]; then
    SOURCE_DIR="${SCRIPT_DIR}"
elif [ -n "${SITEOPS_AGENT_SOURCE_URL:-}" ]; then
    command -v curl >/dev/null 2>&1 || die "curl is required to download the agent"
    info "Downloading agent from ${SITEOPS_AGENT_SOURCE_URL}"
    for name in main.py requirements.txt; do
        curl -fsSL --proto '=https,http' -o "${WORK_DIR}/${name}" -- "${SITEOPS_AGENT_SOURCE_URL%/}/${name}"
    done
    SOURCE_DIR="${WORK_DIR}"
else
    die "main.py and requirements.txt were not found next to this script; set SITEOPS_AGENT_SOURCE_URL"
fi

# --- install files ---------------------------------------------------------

info "Installing agent into ${INSTALL_DIR}"
install -d -m 0755 -o root -g root -- "${INSTALL_DIR}"
install -d -m 0700 -o root -g root -- "${CONFIG_DIR}" "${STATE_DIR}"
install -m 0644 -o root -g root -- "${SOURCE_DIR}/main.py" "${INSTALL_DIR}/main.py"
install -m 0644 -o root -g root -- "${SOURCE_DIR}/requirements.txt" "${INSTALL_DIR}/requirements.txt"

info "Creating virtualenv"
if [ ! -x "${INSTALL_DIR}/venv/bin/python" ]; then
    python3 -m venv -- "${INSTALL_DIR}/venv"
fi
"${INSTALL_DIR}/venv/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip
"${INSTALL_DIR}/venv/bin/python" -m pip install --quiet --disable-pip-version-check \
    -r "${INSTALL_DIR}/requirements.txt"

# --- configuration (root-only: it holds the enrollment token) --------------

info "Writing ${ENV_FILE}"
ENV_TMP="$(mktemp -- "${CONFIG_DIR}/agent.env.XXXXXX")"
chmod 0600 -- "${ENV_TMP}"
{
    printf 'SITEOPS_URL=%s\n' "${CONTROL_PLANE_URL}"
    printf 'SITEOPS_ENROLLMENT_TOKEN=%s\n' "${ENROLLMENT_TOKEN}"
    printf 'SITEOPS_STATE_DIR=%s\n' "${STATE_DIR}"
} > "${ENV_TMP}"
mv -f -- "${ENV_TMP}" "${ENV_FILE}"

# --- systemd unit ----------------------------------------------------------

info "Writing ${UNIT_FILE}"
UNIT_TMP="$(mktemp -- "${UNIT_FILE}.XXXXXX")"
cat > "${UNIT_TMP}" <<EOF
[Unit]
Description=SiteOps agent
Documentation=man:systemd.service(5)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=root
EnvironmentFile=${ENV_FILE}
Environment=PYTHONUNBUFFERED=1
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/main.py
Restart=always
RestartSec=5
# Stopping the agent also takes down any emergency-terminal shell it spawned.
KillMode=control-group
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 -- "${UNIT_TMP}"
mv -f -- "${UNIT_TMP}" "${UNIT_FILE}"

info "Enabling and starting ${SERVICE_NAME}"
systemctl daemon-reload
systemctl enable -- "${SERVICE_NAME}.service"
systemctl restart -- "${SERVICE_NAME}.service"

info "Done. Check it with: systemctl status ${SERVICE_NAME}  |  journalctl -u ${SERVICE_NAME} -f"
