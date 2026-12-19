"""Web Push delivery and the certificate-check helper used by `alerts.tasks`."""
from __future__ import annotations

import ipaddress
import json
import logging
import socket
import ssl
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from pywebpush import WebPushException, webpush

from .models import PushSubscription

logger = logging.getLogger(__name__)

PUSH_TIMEOUT_SECONDS = 10
PUSH_TTL_SECONDS = 3600
# Push services answer 404/410 when a subscription has expired or been revoked.
GONE_STATUS_CODES = {404, 410}


def vapid_configured() -> bool:
    return bool(settings.WEBPUSH_VAPID_PRIVATE_KEY and settings.WEBPUSH_VAPID_PUBLIC_KEY)


def send_push_notification(subscription: PushSubscription, title: str, body: str) -> bool:
    """Send one Web Push message. Returns True if the push service accepted it.

    Never raises for delivery problems: failures are logged and reported as
    False. A subscription the push service reports as gone (404/410) is deleted.
    """
    if not settings.WEBPUSH_VAPID_PRIVATE_KEY:
        logger.warning("Web Push not sent: WEBPUSH_VAPID_PRIVATE_KEY is not configured.")
        return False

    email = settings.WEBPUSH_VAPID_ADMIN_EMAIL
    sub_claim = email if email.startswith(("mailto:", "https:")) else f"mailto:{email}"
    try:
        webpush(
            subscription_info=subscription.as_subscription_info(),
            data=json.dumps({"title": title, "body": body}),
            vapid_private_key=settings.WEBPUSH_VAPID_PRIVATE_KEY,
            # pywebpush mutates this dict (adds aud/exp), so build a fresh one per call.
            vapid_claims={"sub": sub_claim},
            timeout=PUSH_TIMEOUT_SECONDS,
            ttl=PUSH_TTL_SECONDS,
        )
    except WebPushException as exc:
        status = getattr(exc.response, "status_code", None)
        if status in GONE_STATUS_CODES:
            logger.info("Push subscription %s is gone (%s); deleting.", subscription.pk, status)
            subscription.delete()
        else:
            logger.warning("Web Push to subscription %s failed: %s", subscription.pk, exc)
        return False
    except Exception:  # network errors, malformed keys, ...
        logger.exception("Web Push to subscription %s failed unexpectedly.", subscription.pk)
        return False
    return True


def subscriptions_for_workspace(workspace_id):
    """Push subscriptions of the active members of one workspace (none for None)."""
    if workspace_id is None:
        return PushSubscription.objects.none()
    return PushSubscription.objects.filter(user__workspace_id=workspace_id, user__is_active=True)


def notify_workspace(workspace_id, title: str, body: str) -> int:
    """Push a message to every subscription in ONE workspace. Returns how many were delivered.

    There is deliberately no "push to everyone": an alert's notification must never
    reach another workspace's browsers.
    """
    sent = 0
    for subscription in subscriptions_for_workspace(workspace_id):
        if send_push_notification(subscription, title, body):
            sent += 1
    return sent


def notify_new_alert(alert) -> int:
    """Push a newly opened alert to its own workspace's subscriptions."""
    return notify_workspace(alert.workspace_id, alert.title, alert.message)


def notify_recovered(alert, body: str) -> int:
    """Push "this alert has cleared" to the alert's own workspace's subscriptions."""
    return notify_workspace(alert.workspace_id, f"Resolved: {alert.title}", body)


class UnsafeTarget(Exception):
    """The hostname resolves to an address SiteOps must not connect to."""


def resolve_public_address(hostname: str, port: int = 443) -> str:
    """Resolve ``hostname`` and return one address to connect to.

    Site domains are typed in by tenants, so an uptime or certificate check must not
    become a way to probe the control plane's own network: if ANY address the name
    resolves to is not globally routable (private, loopback, link-local, reserved,
    multicast...), the check is refused. Callers connect to the returned address, not
    to the name again, so the answer can't change between the check and the connection.
    ``SITEOPS_ALLOW_PRIVATE_CHECKS`` lifts the restriction for self-hosted installs that
    monitor internal sites.
    """
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise OSError(f"cannot resolve {hostname}") from exc
    addresses = []
    for *_, sockaddr in infos:
        address = ipaddress.ip_address(sockaddr[0].split("%", 1)[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        addresses.append(address)
    if not addresses:
        raise OSError(f"cannot resolve {hostname}")
    if not getattr(settings, "SITEOPS_ALLOW_PRIVATE_CHECKS", False):
        if any(not address.is_global for address in addresses):
            raise UnsafeTarget(f"{hostname} resolves to a non-public address")
    return str(addresses[0])


def _tls_connection(hostname: str, port: int, timeout: float) -> ssl.SSLSocket:
    """A verified TLS connection to ``hostname`` made via its checked public address."""
    address = resolve_public_address(hostname, port)
    context = ssl.create_default_context()
    # Already the default since Python 3.10; set explicitly so it cannot regress.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    sock = socket.create_connection((address, port), timeout=timeout)
    try:
        return context.wrap_socket(sock, server_hostname=hostname)
    except BaseException:
        sock.close()
        raise


def check_http(hostname: str, timeout: float = 10.0) -> str | None:
    """GET https://<hostname>/ and return None if it answers, else a short reason.

    Any response below 500 counts as "up" (a login page answering 401/403 is fine, and
    so is a redirect, which is not followed: following it could lead to an internal host).
    """
    try:
        with _tls_connection(hostname, 443, timeout) as tls:
            tls.settimeout(timeout)
            request = (
                f"GET / HTTP/1.1\r\nHost: {hostname}\r\nUser-Agent: SiteOps-uptime-check\r\n"
                "Accept: */*\r\nConnection: close\r\n\r\n"
            )
            tls.sendall(request.encode("ascii"))
            status_line = tls.makefile("rb").readline(1024).decode("latin-1")
    except UnsafeTarget:
        return "refused: the domain points to a private or reserved address"
    except ssl.SSLError:
        return "TLS error (invalid or expired certificate)"
    except TimeoutError:
        return f"no response within {int(timeout)}s"
    except (OSError, UnicodeError) as exc:
        return f"connection failed ({type(exc).__name__})"
    parts = status_line.split()
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
        return "invalid HTTP response"
    status = int(parts[1])
    if status >= 500:
        return f"HTTP {status}"
    return None


def get_site_hostname(site) -> str | None:
    """Public hostname to check for a site (``Site.domain``), or None if not set."""
    value = getattr(site, "domain", "")
    return str(value) if value else None


def get_certificate_expiry(hostname: str, port: int = 443, timeout: float = 5.0) -> datetime | None:
    """Return when `hostname`'s TLS certificate expires (aware UTC), or None if
    it could not be fetched. Bounded by `timeout`; never raises on network errors.
    """
    try:
        with _tls_connection(hostname, port, timeout) as tls:
            cert = tls.getpeercert()
        not_after = cert["notAfter"]
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=dt_timezone.utc)
    except UnsafeTarget as exc:
        logger.warning("Not checking the TLS certificate of %s: %s", hostname, exc)
        return None
    except (OSError, ssl.SSLError, KeyError, ValueError) as exc:
        logger.warning("Could not read TLS certificate for %s: %s", hostname, exc)
        return None
