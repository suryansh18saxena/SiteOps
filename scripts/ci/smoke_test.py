#!/usr/bin/env python3
"""End-to-end smoke test against a running SiteOps production stack.

Talks to the stack exactly like a browser and a real server would: over HTTPS through
Caddy (TLS verified against the CA file given), with session cookies and CSRF, and with
a real agent that enrolls over a WebSocket through the same proxy.

Standard library only, so it runs on any CI runner without installing anything.

    E2E_ADMIN_PASSWORD=... python3 scripts/ci/smoke_test.py \
        --base-url https://localhost --cafile caddy-root.crt --username e2e-admin \
        --agent-network container:siteops-e2e-caddy-1 --agent-dir agent

Used by scripts/ci/e2e.sh; exits non-zero on the first failed check.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any


class SmokeFailure(Exception):
    pass


class Client:
    def __init__(self, base_url: str, cafile: str | None) -> None:
        self.base_url = base_url.rstrip("/")
        context = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(self.cookies),
        )

    def _csrf_token(self) -> str:
        for cookie in self.cookies:
            if cookie.name == "csrftoken":
                return cookie.value
        return ""

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, dict, bytes]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        req.add_header("Accept", "application/json, text/html")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if method not in ("GET", "HEAD"):
            # What the web app sends: Django checks Origin and the CSRF cookie/header pair.
            req.add_header("Origin", self.base_url)
            token = self._csrf_token()
            if token:
                req.add_header("X-CSRFToken", token)
        try:
            with self.opener.open(req, timeout=20) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def json(self, method: str, path: str, body: Any = None, expect: int = 200) -> Any:
        status, _, raw = self.request(method, path, body)
        if status != expect:
            raise SmokeFailure(f"{method} {path}: expected {expect}, got {status}: {raw[:300]!r}")
        return json.loads(raw) if raw else None


def check(name: str, func, *args):
    started = time.monotonic()
    try:
        result = func(*args)
    except SmokeFailure as exc:
        print(f"FAIL  {name}: {exc}", flush=True)
        raise
    print(f"ok    {name} ({time.monotonic() - started:.1f}s)", flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--cafile", help="CA certificate to verify the proxy's TLS certificate")
    parser.add_argument("--username", required=True)
    parser.add_argument("--agent-network", help="docker --network value for the agent container (skip agent checks if unset)")
    parser.add_argument("--agent-dir", default="agent")
    parser.add_argument("--agent-name", default="siteops-e2e-agent")
    parser.add_argument("--agent-image", default="python:3.13-slim")
    parser.add_argument("--agent-url", help="ws(s) base URL the agent connects to (default: base URL)")
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for the agent")
    args = parser.parse_args()

    password = os.environ.get("E2E_ADMIN_PASSWORD", "")
    if not password:
        parser.error("set E2E_ADMIN_PASSWORD")

    client = Client(args.base_url, args.cafile)

    # -- public surface through the reverse proxy ------------------------------------
    def healthz():
        data = client.json("GET", "/healthz")
        if data.get("status") != "ok":
            raise SmokeFailure(f"unhealthy: {data}")

    def frontend():
        status, headers, raw = client.request("GET", "/login")
        if status != 200 or b"<html" not in raw.lower():
            raise SmokeFailure(f"login page: {status}")
        lowered = {k.lower(): v for k, v in headers.items()}
        for header in ("strict-transport-security", "x-content-type-options", "x-frame-options"):
            if header not in lowered:
                raise SmokeFailure(f"missing security header {header}")
        if "server" in lowered:
            raise SmokeFailure(f"proxy leaks Server header: {lowered['server']}")

    def installer():
        status, _, raw = client.request("GET", "/install.sh")
        if status != 200 or not raw.startswith(b"#!"):
            raise SmokeFailure(f"install.sh: {status}")
        status, _, raw = client.request("GET", "/agent/main.py")
        if status != 200 or b"SITEOPS_URL" not in raw:
            raise SmokeFailure(f"agent/main.py: {status}")

    def admin_static():
        status, _, _ = client.request("GET", "/static/admin/css/base.css")
        if status != 200:
            raise SmokeFailure(f"collected static files not served: {status}")

    check("health endpoint", healthz)
    check("web app served with security headers", frontend)
    check("agent installer served", installer)
    check("static files served", admin_static)

    # -- authentication ----------------------------------------------------------------
    def anonymous_rejected():
        status, _, _ = client.request("GET", "/api/servers/")
        if status not in (401, 403):
            raise SmokeFailure(f"anonymous API access returned {status}")

    def bad_login():
        client.json("POST", "/api/accounts/login/", {"username": args.username, "password": "wrong-password"}, expect=400)

    def login():
        user = client.json("POST", "/api/accounts/login/", {"username": args.username, "password": password})
        if user.get("role") != "admin":
            raise SmokeFailure(f"expected an admin, got {user}")
        me = client.json("GET", "/api/accounts/me/")
        if me.get("username") != args.username:
            raise SmokeFailure(f"/me returned {me}")

    check("anonymous API access rejected", anonymous_rejected)
    check("wrong password rejected", bad_login)
    check("admin login + session", login)

    for path in ("/api/servers/", "/api/sites/dashboard/", "/api/alerts/", "/api/audit/", "/api/accounts/users/"):
        check(f"GET {path}", client.json, "GET", path)

    # -- a real agent enrolls through the proxy and reports in -------------------------
    if args.agent_network:
        name = f"e2e-{int(time.time())}"
        created = check("add server (CSRF-protected POST)", client.json, "POST", "/api/servers/", {"name": name}, 201)
        server_id = created["server"]["id"]
        agent_base = (args.agent_url or args.base_url).rstrip("/")
        agent_url = agent_base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        agent_url += created["agent_ws_path"]

        # An app that was running before SiteOps came along: no labels, nothing prepared.
        app_name = f"{args.agent_name}-existing-app"

        def start_existing_app():
            result = subprocess.run(
                ["docker", "run", "-d", "--name", app_name, "--restart", "unless-stopped", args.agent_image,
                 "python", "-c", "import time; time.sleep(3600)"],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                raise SmokeFailure(f"docker run failed: {result.stderr.strip()}")

        def started_at():
            cmd = ["docker", "inspect", "--format", "{{.State.StartedAt}}", app_name]
            return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()

        def existing_app_discovered():
            deadline = time.monotonic() + 30
            names: list = []
            while time.monotonic() < deadline:
                fleet = client.json("GET", "/api/sites/dashboard/")["servers"]
                sites = next(s["sites"] for s in fleet if s["id"] == server_id)
                names = [s["container_name"] for s in sites if s["status"] == "active"]
                if app_name in names:
                    return len(names)
                time.sleep(1)
            raise SmokeFailure(f"{app_name} not discovered, got {names}")

        def existing_app_restarts():
            before = started_at()
            client.json("POST", "/api/accounts/reauth/", {"password": password}, expect=204)
            result = client.json("POST", "/api/actions/restart/", {"server_id": server_id, "container": app_name})
            if not result.get("ok") or started_at() == before:
                raise SmokeFailure(f"not restarted: {result}")

        def start_agent():
            cmd = [
                "docker", "run", "-d", "--name", args.agent_name,
                "--network", args.agent_network,
                "-v", f"{os.path.abspath(args.agent_dir)}:/agent:ro",
                "-v", "/var/run/docker.sock:/var/run/docker.sock",
                "-e", f"SITEOPS_URL={agent_url}",
                "-e", f"SITEOPS_ENROLLMENT_TOKEN={created['enrollment_token']}",
                "-e", "SITEOPS_STATE_DIR=/tmp/siteops-agent",
                "-e", "SITEOPS_HEARTBEAT_INTERVAL=3",
            ]
            if args.cafile:
                cmd += ["-v", f"{os.path.abspath(args.cafile)}:/ca.crt:ro", "-e", "SSL_CERT_FILE=/ca.crt"]
            cmd += [
                args.agent_image, "sh", "-c",
                "pip install -q --disable-pip-version-check --root-user-action=ignore "
                "-r /agent/requirements.txt && exec python /agent/main.py",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise SmokeFailure(f"docker run failed: {result.stderr.strip()}")

        def agent_online():
            deadline = time.monotonic() + args.timeout
            server: dict = {}
            while time.monotonic() < deadline:
                server = client.json("GET", f"/api/servers/{server_id}/")
                if server.get("status") == "online" and server.get("last_metrics"):
                    return server
                time.sleep(2)
            logs = subprocess.run(["docker", "logs", "--tail", "40", args.agent_name], capture_output=True, text=True)
            raise SmokeFailure(f"agent did not come online: {server}\n{logs.stdout}{logs.stderr}")

        check("start an unlabelled app before the agent", start_existing_app)
        app_started = started_at()
        check("start agent container", start_agent)
        server = check("agent enrolled over WebSocket and sent metrics", agent_online)
        print(f"      hostname={server.get('hostname')} metrics={sorted(server['last_metrics'])[:6]}", flush=True)
        found = check("unlabelled app discovered on its own", existing_app_discovered)
        print(f"      {found} running container(s) discovered", flush=True)
        if started_at() != app_started:
            raise SmokeFailure("enrolling the agent restarted a running container")
        check("restart action works on it", existing_app_restarts)

    # -- logout ------------------------------------------------------------------------
    def logout():
        client.json("POST", "/api/accounts/logout/", expect=204)
        anonymous_rejected()

    check("logout ends the session", logout)
    print("SMOKE TEST PASSED", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SmokeFailure:
        sys.exit(1)
