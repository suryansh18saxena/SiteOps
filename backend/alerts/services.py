"""Web Push delivery and the certificate-check helper used by `alerts.tasks`."""
from __future__ import annotations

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


def notify_all(title: str, body: str) -> int:
    """Push a new alert to every stored subscription. Returns how many were delivered."""
    return _push_all(title, body)


def notify_recovered(title: str, body: str) -> int:
    """Push a "this alert has cleared" message to every stored subscription."""
    return _push_all(title, body)


def check_http(hostname: str, timeout: float = 10.0) -> str | None:
    """GET https://<hostname>/ and return None if it answers, else a short reason.

    Any response below 500 counts as "up" (a login page answering 401/403 is fine).
    """
    import requests

    try:
        response = requests.get(
            f"https://{hostname}/",
            timeout=timeout,
            allow_redirects=True,
            headers={"User-Agent": "SiteOps-uptime-check"},
            stream=True,
        )
        response.close()
    except requests.exceptions.SSLError:
        return "TLS error (invalid or expired certificate)"
    except requests.exceptions.Timeout:
        return f"no response within {int(timeout)}s"
    except requests.exceptions.RequestException as exc:
        return f"connection failed ({type(exc).__name__})"
    if response.status_code >= 500:
        return f"HTTP {response.status_code}"
    return None


def _push_all(title: str, body: str) -> int:
    sent = 0
    for subscription in PushSubscription.objects.all():
        if send_push_notification(subscription, title, body):
            sent += 1
    return sent


def get_site_hostname(site) -> str | None:
    """Public hostname to check for a site (``Site.domain``), or None if not set."""
    value = getattr(site, "domain", "")
    return str(value) if value else None


def get_certificate_expiry(hostname: str, port: int = 443, timeout: float = 5.0) -> datetime | None:
    """Return when `hostname`'s TLS certificate expires (aware UTC), or None if
    it could not be fetched. Bounded by `timeout`; never raises on network errors.
    """
    context = ssl.create_default_context()
    # Already the default since Python 3.10; set explicitly so it cannot regress.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with socket.create_connection((hostname, port), timeout=timeout) as sock:
            with context.wrap_socket(sock, server_hostname=hostname) as tls:
                cert = tls.getpeercert()
        not_after = cert["notAfter"]
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=dt_timezone.utc)
    except (OSError, ssl.SSLError, KeyError, ValueError) as exc:
        logger.warning("Could not read TLS certificate for %s: %s", hostname, exc)
        return None
