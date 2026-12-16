#!/usr/bin/env bash
#
# SiteOps agent installer. One command on a server that is already in use:
#
#   curl -fsSL https://<siteops>/install.sh | sudo env SITEOPS_AGENT_SOURCE_URL=https://<siteops>/agent \
#       bash -s -- <control-plane-url> <enrollment-token>
#
#   <control-plane-url>   ws(s):// URL of the control plane's agent WebSocket
#                         endpoint. http(s):// is accepted and converted.
#   <enrollment-token>    the single-use token shown by "Add Server". May also be
#                         passed as SITEOPS_ENROLLMENT_TOKEN in the environment
#                         (keeps it out of the process list / shell history).
#
# What it does: installs whatever is missing (Python 3.9+ with venv, Docker Compose,
# Docker itself if the server has no container runtime), copies the agent to
# /opt/siteops-agent with its own virtualenv, writes /etc/siteops-agent/agent.env
# (root-only) and a systemd unit, starts the service and waits until it is connected.
# Running it again updates the agent and keeps extra settings in agent.env.
#
# What it never does: stop, restart or reconfigure containers or any service other than
# siteops-agent. Packages that are already installed are not upgraded by name, and
# needrestart (Ubuntu's "restart services after apt") is switched off for this run.
#
# The agent needs root: it talks to the Docker socket, reloads nginx and backs the
# emergency terminal.
#
# Optional environment:
#   SITEOPS_AGENT_SOURCE_URL   base URL to download main.py / requirements.txt from
#                              when they are not next to this script (e.g. when
#                              the script itself was piped from curl).
#   SITEOPS_INSTALL_DOCKER=0   don't install Docker or Compose when they are missing.

set -euo pipefail
umask 022

INSTALL_DIR="/opt/siteops-agent"
CONFIG_DIR="/etc/siteops-agent"
STATE_DIR="/var/lib/siteops-agent"
ENV_FILE="${CONFIG_DIR}/agent.env"
SERVICE_NAME="siteops-agent"
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
CONNECT_TIMEOUT=45

# Used only when the server has Docker but not "docker compose".
COMPOSE_VERSION="v5.8.1"
COMPOSE_SHA256_x86_64="cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359"
COMPOSE_SHA256_aarch64="e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce"

die() {
    printf 'install.sh: error: %s\n' "$*" >&2
    exit 1
}

warn() {
    printf 'install.sh: warning: %s\n' "$*" >&2
}

info() {
    printf '==> %s\n' "$*"
}

usage() {
    printf 'usage: %s <control-plane-url> <enrollment-token>\n' "${0##*/}" >&2
    exit 2
}

# --- missing dependencies --------------------------------------------------
# stdin is /dev/null for everything that could read it: with "curl | bash", stdin is
# the script itself.

APT_UPDATED=0
apt_update() {
    local attempt
    # Mirrors are briefly inconsistent while they sync, and a partial package list makes
    # installs fail: try again before settling for what there is (one broken third-party
    # repository must not stop the install).
    for attempt in 1 2 3; do
        if apt-get -o DPkg::Lock::Timeout=300 -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq </dev/null; then
            return
        fi
        [ "${attempt}" -eq 3 ] || sleep 10
    done
    printf 'apt-get update reported errors; continuing with the package lists there are\n'
}

apt_install() {
    local attempt output
    for attempt in 1 2 3 4; do
        if [ "${APT_UPDATED}" -eq 0 ]; then
            apt_update
            APT_UPDATED=1
        fi
        if output="$(apt-get -o DPkg::Lock::Timeout=300 -o Acquire::Retries=3 -o Dpkg::Options::=--force-confold \
            install -y -qq --no-install-recommends --no-upgrade "$@" </dev/null 2>&1)"; then
            return 0
        fi
        printf '%s\n' "${output}"
        case "${output}" in
            # The package lists and the mirror disagree (see apt_update): refresh and retry.
            *"Failed to fetch"* | *"held broken packages"*) APT_UPDATED=0 ;;
            *) return 1 ;;
        esac
        [ "${attempt}" -eq 4 ] || sleep $((attempt * 10))
    done
    return 1
}

# Output goes to a log that is only shown if the installation fails.
pkg_install() {
    {
        if command -v apt-get >/dev/null 2>&1; then
            apt_install "$@"
        elif command -v dnf >/dev/null 2>&1; then
            dnf install -y -q "$@" </dev/null
        elif command -v yum >/dev/null 2>&1; then
            yum install -y -q "$@" </dev/null
        elif command -v zypper >/dev/null 2>&1; then
            zypper --non-interactive --quiet install --no-recommends "$@" </dev/null
        elif command -v pacman >/dev/null 2>&1; then
            pacman -S --noconfirm --needed "$@" </dev/null
        else
            printf 'no supported package manager found\n'
            return 1
        fi
    } >>"${WORK_DIR}/packages.log" 2>&1
}

die_missing() {
    tail -n 15 "${WORK_DIR}/packages.log" >&2 2>/dev/null || true
    die "$1"
}

PYTHON=""
find_python() {
    local name
    for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do
        if command -v "${name}" >/dev/null 2>&1 \
            && "${name}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
            PYTHON="${name}"
            return 0
        fi
    done
    return 1
}

has_venv() {
    "${PYTHON}" -c 'import venv, ensurepip' 2>/dev/null
}

ensure_python() {
    local packages
    if ! find_python; then
        info "Installing Python"
        # The distribution's default first, then newer versions shipped next to an old default.
        for packages in python3 python3.12 python3.11 python311 python39 python3.9 python; do
            pkg_install "${packages}" || continue
            if find_python; then break; fi
        done
        find_python || die_missing "python 3.9 or newer is required and could not be installed automatically"
    fi
    if ! has_venv; then
        info "Installing Python venv support"
        pkg_install "${PYTHON}-venv" || true
        has_venv || die_missing "python venv support is missing and could not be installed (Debian/Ubuntu: apt-get install ${PYTHON}-venv)"
    fi
}

install_compose_plugin() {
    local arch expected dir="/usr/local/lib/docker/cli-plugins"
    arch="$(uname -m)"
    case "${arch}" in
        x86_64)  expected="${COMPOSE_SHA256_x86_64}" ;;
        aarch64) expected="${COMPOSE_SHA256_aarch64}" ;;
        *) return 1 ;;
    esac
    # A single file, rather than a package: that could pull in a Docker upgrade, which
    # restarts every container.
    curl -fsSL --proto '=https' -o "${WORK_DIR}/docker-compose" -- \
        "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${arch}" || return 1
    printf '%s  %s\n' "${expected}" "${WORK_DIR}/docker-compose" | sha256sum -c --quiet - || return 1
    install -d -m 0755 -- "${dir}"
    install -m 0755 -- "${WORK_DIR}/docker-compose" "${dir}/docker-compose"
}

ensure_docker() {
    local runtime
    if command -v docker >/dev/null 2>&1; then
        if ! docker compose version >/dev/null 2>&1 && [ "${SITEOPS_INSTALL_DOCKER:-1}" != "0" ]; then
            info "Installing Docker Compose ${COMPOSE_VERSION}"
            install_compose_plugin || warn "could not install Docker Compose; Redeploy and Rollback won't work until it is"
        fi
        return
    fi
    if [ "${SITEOPS_INSTALL_DOCKER:-1}" = "0" ]; then
        warn "docker not found; only server metrics and the terminal will work until it is installed"
        return
    fi
    for runtime in podman kubelet k3s crio lxd incus; do
        if command -v "${runtime}" >/dev/null 2>&1; then
            # Docker changes firewall rules and conflicts with some of these packages.
            warn "docker not found, and not installed because this server uses ${runtime}; only server metrics and the terminal will work"
            return
        fi
    done
    info "Docker not found: installing it with Docker's own script (get.docker.com)"
    if curl -fsSL --proto '=https' -o "${WORK_DIR}/get-docker.sh" https://get.docker.com \
        && sh "${WORK_DIR}/get-docker.sh" </dev/null >"${WORK_DIR}/docker.log" 2>&1 \
        && systemctl enable --now docker >/dev/null 2>&1; then
        info "Docker installed"
    else
        tail -n 5 "${WORK_DIR}/docker.log" >&2 2>/dev/null || true
        warn "could not install Docker; the agent will pick it up once it is installed"
    fi
}

wait_until_connected() {
    local since="$1" deadline log
    command -v journalctl >/dev/null 2>&1 || return 0
    deadline=$((SECONDS + CONNECT_TIMEOUT))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        log="$(journalctl -u "${SERVICE_NAME}" --since "@${since}" --no-pager -o cat 2>/dev/null || true)"
        case "${log}" in
            *"registered with the control plane"*) return 0 ;;
            *"rejected this agent"*) break ;;
        esac
        sleep 1
    done
    printf '%s\n' "${log}" | tail -n 8 >&2
    return 1
}

WORK_DIR=""
cleanup() {
    [ -z "${WORK_DIR}" ] || rm -rf -- "${WORK_DIR}"
}

# Everything runs from main(), called on the last line, so a download that is cut off
# half-way runs nothing at all.
main() {
    # --- arguments ---------------------------------------------------------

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
    local url_re='^wss?://[A-Za-z0-9._~:/?@!&()*+,;=%-]+$'
    local token_re='^[A-Za-z0-9._~+/=-]+$'

    if ! [[ "${CONTROL_PLANE_URL}" =~ ${url_re} ]]; then
        die "control-plane URL must be a ws://, wss://, http:// or https:// URL without spaces or quotes"
    fi
    if ! [[ "${ENROLLMENT_TOKEN}" =~ ${token_re} ]]; then
        die "enrollment token contains unexpected characters"
    fi
    case "${CONTROL_PLANE_URL}" in
        ws://*) warn "${CONTROL_PLANE_URL} is not TLS; tokens and terminal I/O will travel in clear text" ;;
    esac

    # --- preflight ---------------------------------------------------------

    if [ "$(id -u)" -ne 0 ]; then
        die "must be run as root (log in as root, or install sudo)"
    fi
    if ! command -v systemctl >/dev/null 2>&1 || [ ! -d /run/systemd/system ]; then
        die "this server does not run systemd, which the agent needs"
    fi

    # Installing a package must never restart the server's own services.
    export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 NEEDRESTART_MODE=l

    WORK_DIR="$(mktemp -d)"
    trap cleanup EXIT

    command -v curl >/dev/null 2>&1 || pkg_install curl ca-certificates || die_missing "curl is required and could not be installed"
    ensure_python
    ensure_docker

    # --- locate the agent sources ------------------------------------------

    local script_dir="" source_dir name
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
    fi
    if [ -n "${script_dir}" ] && [ -f "${script_dir}/main.py" ] && [ -f "${script_dir}/requirements.txt" ]; then
        source_dir="${script_dir}"
    elif [ -n "${SITEOPS_AGENT_SOURCE_URL:-}" ]; then
        info "Downloading agent from ${SITEOPS_AGENT_SOURCE_URL}"
        for name in main.py requirements.txt; do
            curl -fsSL --proto '=https,http' -o "${WORK_DIR}/${name}" -- "${SITEOPS_AGENT_SOURCE_URL%/}/${name}"
        done
        source_dir="${WORK_DIR}"
    else
        die "main.py and requirements.txt were not found next to this script; set SITEOPS_AGENT_SOURCE_URL"
    fi

    # --- install files -----------------------------------------------------

    info "Installing agent into ${INSTALL_DIR}"
    install -d -m 0755 -o root -g root -- "${INSTALL_DIR}"
    install -d -m 0700 -o root -g root -- "${CONFIG_DIR}" "${STATE_DIR}"
    # The virtualenv first: if it fails, an agent that is already running keeps its files.
    if ! "${INSTALL_DIR}/venv/bin/python" -m pip --version >/dev/null 2>&1; then
        "${PYTHON}" -m venv --clear -- "${INSTALL_DIR}/venv"
    fi
    "${INSTALL_DIR}/venv/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip </dev/null
    "${INSTALL_DIR}/venv/bin/python" -m pip install --quiet --disable-pip-version-check \
        -r "${source_dir}/requirements.txt" </dev/null
    install -m 0644 -o root -g root -- "${source_dir}/main.py" "${INSTALL_DIR}/main.py"
    install -m 0644 -o root -g root -- "${source_dir}/requirements.txt" "${INSTALL_DIR}/requirements.txt"

    # --- configuration (root-only: it holds the enrollment token) ----------

    info "Writing ${ENV_FILE}"
    local env_tmp
    env_tmp="$(mktemp -- "${CONFIG_DIR}/agent.env.XXXXXX")"
    chmod 0600 -- "${env_tmp}"
    {
        printf 'SITEOPS_URL=%s\n' "${CONTROL_PLANE_URL}"
        printf 'SITEOPS_ENROLLMENT_TOKEN=%s\n' "${ENROLLMENT_TOKEN}"
        printf 'SITEOPS_STATE_DIR=%s\n' "${STATE_DIR}"
        # Settings someone added by hand survive a re-install.
        if [ -f "${ENV_FILE}" ]; then
            grep -vE '^[[:space:]]*(SITEOPS_(URL|ENROLLMENT_TOKEN|STATE_DIR|AUTH_TOKEN)=|$)' "${ENV_FILE}" || true
        fi
    } > "${env_tmp}"
    mv -f -- "${env_tmp}" "${ENV_FILE}"

    # --- systemd unit ------------------------------------------------------

    info "Writing ${UNIT_FILE}"
    local unit_tmp
    unit_tmp="$(mktemp -- "${UNIT_FILE}.XXXXXX")"
    cat > "${unit_tmp}" <<UNIT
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
Environment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/main.py
Restart=always
RestartSec=5
# Stopping the agent also takes down any emergency-terminal shell it spawned.
KillMode=control-group
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
UNIT
    chmod 0644 -- "${unit_tmp}"
    mv -f -- "${unit_tmp}" "${UNIT_FILE}"

    info "Enabling and starting ${SERVICE_NAME}"
    local started
    started="$(date +%s)"
    systemctl daemon-reload
    systemctl enable --quiet -- "${SERVICE_NAME}.service"
    systemctl restart -- "${SERVICE_NAME}.service"

    if ! wait_until_connected "${started}"; then
        die "the agent is installed but not connected to SiteOps (last log lines above). If it was rejected, the command has expired or was already used: get a new one from the server's page in SiteOps. Otherwise it keeps retrying by itself."
    fi
    info "Done. This server is connected to SiteOps and its running containers are on the dashboard."
}

main "$@"
