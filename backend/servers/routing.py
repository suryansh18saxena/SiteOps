"""
WebSocket URL patterns for agent connections: ws/agent/<server_id>/ -> AgentConsumer,
which authenticates the agent via its first `register` message and registers the
connection with servers.agent_registry.
"""

from django.urls import path

from .consumers import AgentConsumer

websocket_urlpatterns: list = [
    path("ws/agent/<uuid:server_id>/", AgentConsumer.as_asgi()),
]
