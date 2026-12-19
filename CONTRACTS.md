# SiteOps — shared contracts

Read this before building any feature. It defines the interfaces between pieces so
features built in parallel don't collide. Don't change a contract here without
updating every app that depends on it.

## Repo layout

```
backend/     Django control plane (DRF + Channels), venv already set up
frontend/    Next.js PWA (App Router, TS, Tailwind), already scaffolded
agent/       Python agent that runs on each managed server
docker-compose.dev.yml   Postgres + Redis for local dev (already running)
```

Backend apps, one per feature, already created and wired into
`INSTALLED_APPS` / `controlplane/urls.py` (`/api/<app>/...`) / `controlplane/asgi.py`:

| App | Owns |
|---|---|
| `accounts` | Workspaces (tenants) + sign-up, login, 2FA (django-otp), roles (admin/viewer), step-up re-auth |
| `servers` | `Server` model (**already created**, don't duplicate), enrollment API, agent WebSocket consumer, `agent_registry` |
| `sitesapp` | `Site`/container model, auto-discovery (consumes Docker events forwarded by the agent) |
| `actions` | Allowlisted one-click actions (restart, compose pull && up -d, nginx reload, rollback) |
| `audit` | Audit log model + a helper every other app calls after any state-changing action |
| `alerts` | Celery beat checks (health, SSL expiry, resource thresholds, agent-disconnected) + Web Push |
| `logstream` | Live log tail/search over WebSocket |
| `terminal` | Emergency raw terminal, session-recorded |

Already built for you (do not rebuild, import/extend instead):
- `accounts.models.User` — custom user, has `.role` (`admin`/`viewer`). `AUTH_USER_MODEL` is already set.
- `accounts.models.Workspace` — the tenant; `User.workspace`. See "Workspaces and sign-up" below:
  **every** query in a request/consumer path must be workspace-scoped.
- `servers.models.Server` — `id` (UUID), `workspace`, `name` (unique per workspace), `hostname`,
  `status`, `enrollment_token_hash`, `auth_token_hash`, `last_seen_at`, `created_by`, `created_at`.
- `servers.agent_registry` — the API every feature uses to talk to a connected agent (see below).
- `controlplane/asgi.py` routes `websocket` to the combined `servers`/`logstream`/`terminal`
  routing modules (see "WebSocket routing" below) — don't touch `asgi.py` itself.
- `controlplane/urls.py` already includes every app's `urls.py` under `/api/<app>/` — just fill in
  your own app's `urls.py`, don't touch the root file.

## Talking to an agent from Django code

Don't touch WebSockets directly from `actions`/`terminal`/`logstream`/`alerts`. Use:

```python
from servers.agent_registry import send_command

result = await send_command(
    server_id=str(server.id),
    command_type="restart_container",
    payload={"container": "clientname_web_1"},
    timeout=30,
)
```

Raises `ConnectionError` if the agent isn't connected, `asyncio.TimeoutError` if it doesn't
reply in time. A `command_result` only resolves the command if it comes from the agent of the
server the command was sent to. `send_command` itself does not check workspaces: look the server
up with `Server.objects.for_user(user)` first. The `servers` feature build implements the consumer that registers/unregisters
connections in `agent_registry` and resolves pending commands when a `command_result` arrives.

## WebSocket message envelope (control plane <-> agent)

Every message, both directions, is JSON:

```json
{"type": "<message_type>", "request_id": "<uuid, omit if not a reply-expecting message>", "payload": {}}
```

Agent -> control plane message types:
- `register` — first message after connecting; `payload: {auth_token, hostname}`
- `heartbeat` — periodic; `payload: {cpu_pct, mem_pct, disk_pct, ...}` (full shape under
  "Metrics history & dashboards" below)
- `docker_event` — container start/stop/die; `payload: {event, container_id, container_name, labels}`
  (auto-discovery: every running container is registered/updated as a `Site`; the label
  `siteops.managed=false` opts one out. `labels` holds only `siteops.*` and `com.docker.compose.*`)
- `log_chunk` — streamed log lines; `payload: {container, lines: [...]}`
- `terminal_data` — raw PTY output; `payload: {session_id, data}`
- `command_result` — reply to a command the control plane sent; `payload: {ok, output, error}`

Control plane -> agent message types (sent via `send_command`):
- `restart_container` — `payload: {container}`
- `compose_pull_up` — `payload: {compose_project}`
- `nginx_reload` — `payload: {}`
- `rollback` — `payload: {compose_project, target_tag}`
- `get_logs` — `payload: {container, lines, search?}`
- `open_terminal` / `terminal_input` / `close_terminal` — `payload: {session_id, data?}`

These are the **only** allowlisted actions. Don't add arbitrary shell execution outside
the explicit raw-terminal feature.

## Auth conventions

- Browser <-> API: Django session auth + CSRF (already the DRF default in `settings.py`).
  2FA via `django-otp` gates login; step-up re-auth means re-checking the OTP/password
  before a destructive action or opening a terminal — implement as a decorator/permission
  class in `accounts`, reusable by `actions` and `terminal`.
- Agent <-> control plane: an enrollment token (single-use, shown once in the install
  command) is exchanged on first connect for a long-lived `auth_token`, both stored as
  hashes on `Server`. Never store either in plaintext.

## Cross-app function contracts (features are being built in parallel — stick to these exactly)

Three functions glue the apps together. Each is owned by exactly one app; every other
app calls it by name and assumes it exists, even before it's actually written — mock it
in your own tests rather than waiting:

- `servers.agent_registry.send_command(server_id, command_type, payload=None, timeout=30)`
  — already implemented. `actions`, `terminal`, `logstream` call this; never talk to the
  WebSocket layer directly.
- `sitesapp.services.handle_docker_event(server, event_type, payload)` — owned by `sitesapp`.
  Called by the `servers` app's `AgentConsumer` whenever the agent sends a `docker_event`
  message, to create/update a `Site` for auto-discovery. `servers`: call it, don't implement
  discovery logic yourself. `sitesapp`: implement it, and in your own tests call it directly
  rather than standing up a WebSocket.
- `audit.services.log_action(actor, action, server=None, site=None, result="success", detail="", workspace=None)`
  — owned by `audit`. The entry's workspace is `workspace` if given, else the actor's, else the
  server's/site's, else none (then no workspace's audit log lists it). Called by `accounts` (login/logout), `actions` (every action),
  `terminal` (session open/close) after anything state-changing. `audit`: implement it to
  create an append-only log row. Everyone else: call it, and mock it in your own tests.

## WebSocket routing (each consumer-owning app has its own routing.py)

`servers/routing.py`, `logstream/routing.py`, `terminal/routing.py` each already exist with
an empty `websocket_urlpatterns` list. `controlplane/asgi.py` already imports and concatenates
all three — don't touch `asgi.py`. If your feature adds a consumer, add its path to **your own
app's** `routing.py` only.

## Fan-out from the agent connection to browser consumers

The agent's connection is owned by `servers.AgentConsumer`. When it receives a `log_chunk` or
`terminal_data` message from the agent, it forwards it via the channel layer to a group —
it does not need to know who's listening:
- logs: `channel_layer.group_send(f"logs_{server_id}", {"type": "log.chunk", **payload})`
- terminal: `channel_layer.group_send(agent_registry.terminal_group(server_id, session_id), {"type": "terminal.data", **payload})`
  (`terminal_group` hashes server id + session id, so an agent can only feed terminal sessions on
  its own server; agents are run by tenants and are not trusted across workspaces)

`logstream`'s and `terminal`'s browser-facing consumers `group_add` themselves to the matching
group on connect (`logs_<server_id>` / `terminal_group(server_id, session_id)`), only after checking
the server is in the user's workspace, and define a handler method
matching the `type` (`log_chunk` -> `async def log_chunk(self, event)`, same pattern for
`terminal_data`). This is a naming convention, not a function call — build your side
independently and it'll line up.

## Server metrics

`servers.models.Server` owns a `last_metrics` JSON field (added by the `servers` feature build,
e.g. `{"cpu_pct": .., "mem_pct": .., "disk_pct": ..}`), updated whenever a `heartbeat` message
arrives. `sitesapp`'s dashboard API reads `server.last_metrics` directly — don't duplicate
metrics storage elsewhere. Time-series history lives in `ServerMetricSample` /
`SiteMetricSample` (see below) and is only read through the two metrics endpoints.

## Metrics history & dashboards

### Heartbeat payload (agent -> control plane, every ~15s)

```
{
  cpu_pct, mem_pct, disk_pct,                  # floats, percent (unchanged)
  load1, load5, load15,                        # os.getloadavg()
  mem_total_bytes, mem_used_bytes,             # used = total - available (matches mem_pct)
  disk_total_bytes, disk_used_bytes,           # "/" filesystem
  net_rx_bps, net_tx_bps,                      # bytes/s since previous heartbeat, summed over
                                               # non-loopback NICs (Docker veth*/docker*/br-* excluded)
  disk_read_bps, disk_write_bps,               # bytes/s since previous heartbeat
  uptime_s, cpu_count,
  containers: [                                # all but siteops.managed=false (see SITEOPS_MANAGED_ONLY),
    {name, id, status, health, restart_count,  # incl. stopped ones (their metrics are null)
     cpu_pct, mem_bytes, mem_limit_bytes, mem_pct, net_rx_bps, net_tx_bps}
  ]
}
```

Any value may be `null`: every `*_bps` and container `cpu_pct` on the first heartbeat after
the agent starts (rates are deltas between consecutive heartbeats; a counter that went
backwards also gives `null`), and anything the host can't report. `health` is the Docker
healthcheck status (`healthy`/`unhealthy`/`starting`) or `null`. Container stats use docker-py
one-shot stats on a few daemon threads, bounded to ~8s; if Docker is slow or down the
heartbeat still goes out with `containers: []`.

Control plane (`servers.AgentConsumer._save_heartbeat`): stores the payload minus
`containers` in `Server.last_metrics` (numbers coerced, non-numeric -> `null`), inserts one
`servers.ServerMetricSample`, then calls `sitesapp.services.record_container_metrics(server,
containers, ts)`, which updates `Site.last_metrics` / `health` / `restart_count` /
`last_seen_at` and inserts a `sitesapp.SiteMetricSample` for each container that matches an
existing `Site` on that server (unknown containers are ignored — auto-discovery creates
sites). `Site.last_metrics`, `health` (`""` if no healthcheck) and `restart_count` are in
`SiteSerializer`, so they appear in `GET /api/sites/<id>/` and in every site row of
`GET /api/sites/dashboard/`. Samples older than `METRICS_RETENTION_DAYS` (default 7) are
deleted hourly by the Celery beat task `servers.tasks.prune_metric_samples`.

### Metrics query API (any authenticated user; unauthenticated -> 403)

```
GET /api/servers/metrics/?metric=<m>&range=<r>[&server=<uuid>]...   # omit server = all servers
GET /api/sites/metrics/?metric=<m>&range=<r>[&site=<id>]...           # omit site = all ACTIVE sites
```

- `range` ∈ `15m | 1h | 6h | 24h | 7d` (default `1h`) -> `step_seconds` `15 | 30 | 180 | 900 | 7200`.
- server `metric` ∈ `cpu_pct, mem_pct, disk_pct, load1, net_rx_bps, net_tx_bps, disk_read_bps, disk_write_bps`
- site `metric` ∈ `cpu_pct, mem_pct, mem_bytes, net_rx_bps, net_tx_bps`
- Unknown metric/range or a malformed `server`/`site` id -> 400. Repeat `server=`/`site=` to
  select several; well-formed ids that don't exist are simply absent from `series`.

```json
{"metric": "cpu_pct", "range": "6h", "step_seconds": 180,
 "from": "2026-11-14T06:03:00Z", "to": "2026-11-14T12:02:41.123456Z",
 "series": [{"id": "<server uuid | site id, as string>", "name": "<server name | site display_name or container_name>",
             "points": [[1794636180000, 12.3], [1794636360000, null], ...]}]}
```

Points are `[epoch_ms (int), average of the samples in that bucket | null]`, one per bucket,
buckets aligned to multiples of `step_seconds`, from `from` (first full bucket in the
range) through the bucket containing `to` (now) — at most ~120. `null` = no samples in
that bucket (agent offline, or occasionally at `15m`/15s resolution when a heartbeat
lands just across a bucket edge), so charts show gaps. Series are ordered by server name /
site display name. A server/site with no samples still gets a series of all-`null` points.

### Saved dashboards (`dashboards` app, any authenticated user, strictly owner-scoped)

```
GET    /api/dashboards/        -> [{id, name, is_default, widgets, layouts, updated_at}], default first then name.
                                  A user with none gets one created: {name: "Overview", is_default: true,
                                  widgets: [], layouts: {}} (frontend seeds default widgets when widgets is empty).
POST   /api/dashboards/        {name, widgets?, layouts?, is_default?} -> 201 + the dashboard
GET    /api/dashboards/<id>/
PATCH  /api/dashboards/<id>/   any subset of {name, is_default, widgets, layouts} (what the frontend uses to save)
PUT    /api/dashboards/<id>/   full update (name required)
DELETE /api/dashboards/<id>/   -> 204 (deleting the last one is fine; the next GET recreates "Overview")
```

Another user's dashboard id -> 404. Setting `is_default: true` clears it on the user's other
dashboards (at most one default per user, also enforced in the DB). Validation (400 otherwise):
`name` 1-100 chars; `widgets` a list of ≤ 50 objects, each with string `id` (1-64 chars), string
`type` (1-64 chars), optional `config` object (extra keys allowed), ≤ 64 KB serialized;
`layouts` an object of breakpoint name (1-64 chars) -> list of objects with string `i` (1-64
chars) and integer `x`, `y`, `w`, `h` in 0..1000 (extra keys such as react-grid-layout's
`moved`/`static`/`minW` allowed), ≤ 64 KB serialized.

## Agent install flow — who owns what

`servers`: the "Add Server" API generates the enrollment token and returns an install command
string (e.g. `curl -fsSL https://<host>/install.sh | bash -s <token>`) — you do NOT need the
install endpoint/script to actually exist yet, just return the string.
`agent`: owns `agent/main.py` and writes `agent/install.sh` (sets up the agent to run as a
systemd service, outbound WebSocket to the control plane). These are independent of each
other for this pass — don't block on wiring them together yet.

## Frontend collision avoidance

Several backend features would naturally want to add UI into `dashboard` or `sites/[siteId]`
(e.g. action buttons, push-subscribe button). For this pass, **don't edit a route folder you
don't own**. If your feature needs UI, either it has its own route already stubbed for it, or
build a standalone component under `frontend/src/components/` and note in your report that
wiring it into the owning page is a follow-up. Route ownership:
- `login` → accounts, `servers/add` → servers, `dashboard` + `sites/[siteId]` → sitesapp,
  `audit` → audit, `terminal/[serverId]` → terminal.
- `actions` (no route of its own) and `alerts` (no route of its own) are backend+tests only
  this pass; each may add one standalone component file under `frontend/src/components/`
  if useful, but should not edit any page.tsx they don't own.

## Audit logging

Any state-changing action (login, restart, redeploy, rollback, terminal session open/close,
role change) must call the `audit` app's logging helper (`audit.services.log_action(...)` —
define it as part of the `audit` build) with: actor user, action type, target server/site,
result, timestamp. Audit entries are append-only — never update or delete one.

## Testing

Each app's tests live in its own `tests.py` (or `tests/` package) and run with:

```
cd backend && ./venv/bin/pytest <app>/
```

Use `model_bakery` for building test fixtures instead of hand-rolled factories. Mock
`servers.agent_registry.send_command` in tests that don't need a real agent connection.

## Frontend routes (already stubbed, fill these in)

`frontend/src/app/{login,dashboard,servers/add,sites/[siteId],audit,terminal/[serverId]}/page.tsx`

Call the backend at `NEXT_PUBLIC_API_BASE` (default `http://localhost:8000`) — add that env
var to `.env.local` if you need it. Don't restructure routes other features depend on.

Use `frontend/src/lib/api.ts` (already created) for all backend calls: `apiFetch`/`apiJson`
handle the API base URL, CSRF header, and credentials; `wsUrl(path)` builds a WebSocket URL
from the same base. Don't hand-roll fetch/CSRF logic in a page. `@xterm/xterm`,
`@xterm/addon-fit`, and `swr` are already installed if you need them.

**Don't run `pip install` or `npm install`** — everything needed for all nine features is
already installed (backend: Django, DRF, Channels+channels-redis, Celery+redis, psycopg2,
django-otp, django-axes, django-cors-headers, docker, psutil, pywebpush, pytest+pytest-django,
model_bakery; frontend: next, react, tailwind, @xterm/*, swr). Installing concurrently with
other feature builds can corrupt the shared venv/node_modules. If you genuinely need a new
package, say so in your final report instead of installing it.

## Disconnecting and removing servers

All three are admin-only, require fresh re-auth (`FreshAuthRequired`, 403 `reauth_required`)
and write an audit entry (`server_disconnect`, `server_reenroll`, `server_remove`).

- `POST /api/servers/<id>/disconnect/` — clears the agent's auth + enrollment token hashes,
  sets the server offline and kicks the live connection. Sites and history are kept.
- `POST /api/servers/<id>/enroll/` — issues a new one-time install command (same response
  shape as add-server); the old auth token stops working and a running agent is kicked.
- `DELETE /api/servers/<id>/` — revokes, kicks, then deletes the server with its sites,
  metric samples and alerts. Audit entries (plain `server_id`) and terminal recordings
  (`TerminalSession.server` → NULL, `server_name` snapshot) are kept.
- Kicking goes through the channel layer group `agent-<server_id>` with message type
  `agent.kick`; the `AgentConsumer` closes with code **4403**. A heartbeat from a server whose
  `auth_token_hash` is empty (revoked) or that no longer exists also closes with 4403.
- The agent treats 4401/4403 as "rejected": it logs an error and retries every 5 minutes
  instead of backing off from 1s.

## Accounts, alerts and site management API (added after the first pass)

Accounts (`/api/accounts/`):
- `GET me/` and every user object: `{id, username, email, role, is_active, last_login, date_joined, two_factor_enabled,
  workspace: {id, name} | null}` (null only for a Django superuser outside every workspace).
- `POST password/` `{current_password, new_password}` -> 204 (keeps this session, ends the others).
- `POST 2fa/setup/` -> `{otpauth_url, secret, qr_svg}`; `POST 2fa/verify/` `{token}`; `POST 2fa/disable/` (fresh re-auth).
- `GET users/` (admin; own workspace only); `POST users/` `{username, email?, role, password}` (admin + fresh
  re-auth; the new user joins the admin's workspace; usernames are global and case-insensitively unique).
- `PATCH users/<id>/` any of `{email, role, is_active, password, reset_two_factor}`; `DELETE users/<id>/`
  (admin + fresh re-auth; another workspace's user id -> 404). An admin can't demote, deactivate or delete their
  own account. A user with
  recorded terminal sessions can't be deleted (409): deactivate instead.
- `login/`, `reauth/`, `2fa/verify/` and `password/` share the `auth` throttle (default 20/min, 429 when exceeded).

Alerts (`/api/alerts/`):
- `GET ?state=open|resolved|all[&server=<uuid>]` -> `{open, unacknowledged, results: [{id, kind, title, message,
  server, server_name, site, site_name, created_at, resolved_at, acknowledged_at, acknowledged_by}]}` (max 200).
- `POST <id>/ack/` (admin) marks an alert acknowledged.
- Kinds: `server_stale`, `agent_disconnected`, `resource_threshold`, `ssl_expiry`, `site_down`,
  `site_unhealthy`, `site_http`. A push is sent when an alert opens and again when it clears
  (`ALERTS_NOTIFY_RECOVERY`), only to the push subscriptions of active users in the alert's workspace.

Sites (`/api/sites/<id>/`):
- `Site.domain` (in every site object): public hostname, set from the label `siteops.domain` or by an admin.
- `PATCH` `{display_name?, domain?}` and `DELETE` (forget a site and its history): admins only.

Terminal recordings are stored as `terminal.TerminalRecordingChunk` rows (one per output chunk);
`TerminalSession.events` / `.transcript` read them (plus the legacy `recording` text field).

`GET /healthz` (no auth) -> 200 when Postgres and Redis answer, else 503.

## Workspaces and sign-up

### Model

- `accounts.Workspace` — `{id, name (CharField 100), created_at}`: one tenant.
- `User.workspace` — FK, `PROTECT`, related_name `members`. Nullable in the DB only for Django
  superusers / legacy rows. A **non-superuser without a workspace has no API access at all**: the
  project-wide DRF authentication class `accounts.authentication.WorkspaceSessionAuthentication`
  treats them as logged out (403 everywhere), and login refuses them (403). A superuser without a
  workspace is let in but sees an empty world. `User.objects.create_superuser` (so
  `manage.py createsuperuser`) attaches the superuser to the oldest workspace, creating "Default"
  if there is none.
- Owned by a workspace: `servers.Server.workspace` (non-null, `CASCADE`); through the server:
  `Site`, `ServerMetricSample`, `SiteMetricSample`, the agent connection and its log/terminal
  groups. `alerts.Alert.workspace` (non-null, set from the server/site in `save()` if omitted).
  `audit.AuditLogEntry.workspace` and `terminal.TerminalSession.workspace` (nullable, `SET_NULL`;
  a session keeps it after its server is removed). Dashboards stay owner-scoped.
- `Server.name` is unique per workspace (`UniqueConstraint(workspace, name)`): two workspaces may
  both have a "web-1". Open alerts are unique per `(workspace, kind, key)`.
- Migration: `accounts.0004_default_workspace` creates the workspace **`theangaarlabs`** (also on
  an empty database) and assigns to it every existing user, server, alert, audit entry and
  terminal session.

### Scoping rule (every app)

Never look up a tenant-owned row with a bare `Model.objects...` in a view, serializer, consumer or
service that runs for a user. Every owned model's manager has `for_user(user)` /
`for_workspace(workspace_id)` (`accounts.tenancy.WorkspaceScopedQuerySet`), and
`accounts.tenancy.scoped_or_404(model_or_queryset, user, **lookup)` replaces `get_object_or_404`:

```python
servers = Server.objects.for_user(request.user)          # lists: only the caller's workspace
server = scoped_or_404(Server, request.user, pk=server_id)  # another workspace's id -> 404
```

- Lists return only the caller's workspace; another workspace's id is **404** (never 403, so ids
  can't be probed) — the same as an id that doesn't exist. Metrics queries silently drop foreign ids.
- Actions (`server_id` in the body) -> 404 `server_not_found`, and nothing is sent to the agent.
- WebSockets: `ws/logs/<server_id>/<container>/` closes with **4404** before accepting when the
  server isn't in the user's workspace; `ws/terminal/<server_id>/` behaves exactly as for an
  unknown server (accepts, sends `{"type":"error","detail":"Unknown server."}`, closes **4404**);
  no command reaches the agent and no session is recorded.
- `GET /api/terminal/preflight/?server=<uuid>` (optional param) -> 404 unless the server is in the
  caller's workspace.
- Celery checks run across all workspaces but keep them apart: an alert takes its server's
  workspace, de-duplication is per workspace (two workspaces watching the same hostname get one
  alert each; the hostname is fetched once), and pushes go only to that workspace's subscriptions
  (`alerts.services.notify_workspace` / `notify_new_alert` / `notify_recovered`; there is no
  "push to everyone").
- The Django admin (`/admin/`, superusers only) is the one place that sees every workspace.

### Endpoints

```
GET  /api/accounts/signup/      (no auth)  -> {"open": true|false}
POST /api/accounts/signup/      (no auth)  {workspace_name, username, email, password}
       -> 201 + the same user object as GET /api/accounts/me/ (role "admin", its new workspace)
PATCH /api/accounts/workspace/  (admin + fresh re-auth) {name} -> 200 {id, name}
```

- Sign-up creates the workspace and its first user as **admin**, logs them in (session cookie, like
  login), marks fresh auth like a password login, and writes the audit entry `signup`. CSRF is
  handled as for login (DRF only checks CSRF for an already-authenticated session; send the
  `X-CSRFToken` header as `apiFetch` does anyway).
- Validation -> 400 with DRF field errors (`{"username": ["..."]}`): `workspace_name` 1-100 chars
  after trimming; `username` Django-valid (letters, digits, `@.+-_`, <= 150) and unique across the
  whole system, case-insensitively; `email` valid and required; `password` through
  `AUTH_PASSWORD_VALIDATORS` (errors under `password`).
- `SITEOPS_ALLOW_SIGNUP` (env, default true) false -> POST 403 `{"detail": "Sign-up is closed."}`.
- Throttle scope `signup`, per client IP (also for a logged-in caller), default `5/hour`
  (`SITEOPS_SIGNUP_THROTTLE`); every POST counts, including rejected ones; exceeding it -> 429.
  `GET` is not throttled.
- Workspace rename: `name` 1-100 chars after trimming (400 otherwise); viewer -> 403; stale
  session -> 403 `reauth_required`; audit `workspace_rename`.

## Outbound checks (website and certificate)

`alerts.services.check_http` and `get_certificate_expiry` resolve the site's domain once and
refuse it (no connection made) when any resolved address is not globally routable, then
connect to that checked address with the domain as TLS SNI/Host. Redirects are not
followed; any status below 500 counts as up. `SITEOPS_ALLOW_PRIVATE_CHECKS=true` lifts the
address check (single-team installs monitoring internal sites only).
