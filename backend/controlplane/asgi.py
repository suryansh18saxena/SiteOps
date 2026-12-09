"""
ASGI config for controlplane project.

Routes HTTP to Django normally, and WebSocket connections to the `servers` app's
routing module (agent connections) — see servers/routing.py and servers/consumers.py,
owned by the servers feature build.
"""

import os

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "controlplane.settings")

django_asgi_app = get_asgi_application()

import logstream.routing  # noqa: E402  (must come after django apps are loaded)
import servers.routing  # noqa: E402
import terminal.routing  # noqa: E402

websocket_urlpatterns = (
    servers.routing.websocket_urlpatterns
    + logstream.routing.websocket_urlpatterns
    + terminal.routing.websocket_urlpatterns
)

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": AuthMiddlewareStack(URLRouter(websocket_urlpatterns)),
    }
)
