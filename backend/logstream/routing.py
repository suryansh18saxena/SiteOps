"""WebSocket URL patterns for the browser-facing live log consumer."""

from django.urls import re_path

from logstream.consumers import LogConsumer

websocket_urlpatterns: list = [
    re_path(
        r"^ws/logs/(?P<server_id>[0-9a-f-]{36})/(?P<container_name>[^/]+)/$",
        LogConsumer.as_asgi(),
    ),
]
