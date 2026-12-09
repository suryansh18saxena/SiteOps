"""WebSocket URL patterns for the browser-facing emergency terminal consumer."""

from django.urls import path

from .consumers import TerminalConsumer

websocket_urlpatterns: list = [
    path("ws/terminal/<uuid:server_id>/", TerminalConsumer.as_asgi()),
]
