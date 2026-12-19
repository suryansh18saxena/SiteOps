"""
Tests for the live-log-streaming WebSocket consumer.

No pytest-asyncio in this venv, so each async scenario lives in a small
``async def`` helper driven synchronously via ``asgiref.sync.async_to_sync``
inside an ordinary ``def test_...`` method (keeps pytest-django's DB fixtures
happy and avoids pulling in a new test-runner package).

``servers.agent_registry.send_command`` is mocked throughout -- there's no
real agent connection in tests, per CONTRACTS.md.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from model_bakery import baker

from logstream.routing import websocket_urlpatterns

application = URLRouter(websocket_urlpatterns)


def make_communicator(server_id, container, user):
    path = f"/ws/logs/{server_id}/{container}/"
    communicator = WebsocketCommunicator(application, path)
    communicator.scope["user"] = user
    return communicator


# transaction=True: database_sync_to_async closes "old" connections, which on PostgreSQL
# would close the connection held open by a per-test transaction.
@pytest.mark.django_db(transaction=True)
class TestLogConsumer:
    def _make_user(self):
        return baker.make("accounts.User")

    def test_rejects_unauthenticated(self):
        async def scenario():
            from django.contrib.auth.models import AnonymousUser

            server_id = uuid4()
            communicator = make_communicator(server_id, "web_1", AnonymousUser())
            connected, _ = await communicator.connect()
            assert connected is False
            await communicator.disconnect()

        async_to_sync(scenario)()

    def test_connect_sends_initial_batch_from_get_logs(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)
            canned = {"ok": True, "output": ["line 1", "line 2", "line 3"]}

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(return_value=canned),
            ) as mocked:
                communicator = make_communicator(server_id, "web_1", user)
                connected, _ = await communicator.connect()
                assert connected is True

                message = await communicator.receive_json_from()
                assert message["type"] == "log_batch"
                assert message["container"] == "web_1"
                assert message["lines"] == ["line 1", "line 2", "line 3"]

                mocked.assert_awaited_once()
                _, kwargs = mocked.call_args
                assert kwargs["server_id"] == str(server_id)
                assert kwargs["command_type"] == "get_logs"
                assert kwargs["payload"] == {"container": "web_1", "lines": 200}

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_connect_reports_error_when_agent_offline(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(side_effect=ConnectionError("agent offline")),
            ):
                communicator = make_communicator(server_id, "web_1", user)
                connected, _ = await communicator.connect()
                assert connected is True

                message = await communicator.receive_json_from()
                assert message["type"] == "error"
                assert "not connected" in message["message"]

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_client_can_request_more_history_with_search(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)
            first_batch = {"ok": True, "output": ["l1"]}
            second_batch = {"ok": True, "output": ["l1", "l2", "ERROR boom"]}

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(side_effect=[first_batch, second_batch]),
            ) as mocked:
                communicator = make_communicator(server_id, "web_1", user)
                await communicator.connect()
                await communicator.receive_json_from()  # initial batch

                await communicator.send_json_to(
                    {"action": "fetch", "lines": 500, "search": "ERROR"}
                )
                message = await communicator.receive_json_from()

                assert message["type"] == "log_batch"
                assert message["lines"] == ["l1", "l2", "ERROR boom"]
                assert message["search"] == "ERROR"

                assert mocked.await_count == 2
                _, kwargs = mocked.call_args
                assert kwargs["payload"] == {
                    "container": "web_1",
                    "lines": 500,
                    "search": "ERROR",
                }

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_group_send_log_chunk_is_forwarded_to_browser(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)
            canned = {"ok": True, "output": []}

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(return_value=canned),
            ):
                communicator = make_communicator(server_id, "web_1", user)
                await communicator.connect()
                await communicator.receive_json_from()  # initial batch

                from channels.layers import get_channel_layer

                channel_layer = get_channel_layer()
                await channel_layer.group_send(
                    f"logs_{server_id}",
                    {
                        "type": "log.chunk",
                        "container": "web_1",
                        "lines": ["new log line"],
                    },
                )

                message = await communicator.receive_json_from()
                assert message["type"] == "log_chunk"
                assert message["container"] == "web_1"
                assert message["lines"] == ["new log line"]

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_group_send_log_chunk_for_other_container_is_ignored(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)
            canned = {"ok": True, "output": []}

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(return_value=canned),
            ):
                communicator = make_communicator(server_id, "web_1", user)
                await communicator.connect()
                await communicator.receive_json_from()  # initial batch

                from channels.layers import get_channel_layer

                channel_layer = get_channel_layer()
                await channel_layer.group_send(
                    f"logs_{server_id}",
                    {
                        "type": "log.chunk",
                        "container": "some_other_container",
                        "lines": ["should not arrive"],
                    },
                )

                assert await communicator.receive_nothing(timeout=0.2) is True

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_string_output_is_split_and_failed_result_reports_error(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)
            results = [
                {"ok": True, "output": "a\nb\n"},
                {"ok": False, "output": "", "error": "no such container"},
            ]

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(side_effect=results),
            ):
                communicator = make_communicator(server_id, "web_1", user)
                await communicator.connect()
                message = await communicator.receive_json_from()
                assert message["lines"] == ["a", "b"]

                await communicator.send_json_to({"action": "fetch", "lines": 10})
                message = await communicator.receive_json_from()
                assert message == {"type": "error", "message": "no such container"}

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_lines_are_clamped_and_bad_messages_report_errors(self):
        async def scenario():
            user = await self._amake_user()
            server_id = await self._amake_server(user)

            with patch(
                "servers.agent_registry.send_command",
                new=AsyncMock(return_value={"ok": True, "output": []}),
            ) as mocked:
                communicator = make_communicator(server_id, "web_1", user)
                await communicator.connect()
                await communicator.receive_json_from()

                await communicator.send_json_to({"action": "fetch", "lines": 10**9})
                await communicator.receive_json_from()
                assert mocked.call_args.kwargs["payload"] == {
                    "container": "web_1",
                    "lines": 5000,
                }

                await communicator.send_to(text_data="not json")
                assert (await communicator.receive_json_from())["type"] == "error"
                await communicator.send_json_to({"action": "rm -rf"})
                assert (await communicator.receive_json_from())["type"] == "error"
                assert mocked.await_count == 2

                await communicator.disconnect()

        async_to_sync(scenario)()

    def test_live_chunks_flow_while_initial_fetch_is_pending(self):
        async def scenario():
            import asyncio

            from channels.layers import get_channel_layer

            user = await self._amake_user()
            server_id = await self._amake_server(user)
            release = asyncio.Event()

            async def slow_send_command(**kwargs):
                await release.wait()
                return {"ok": True, "output": ["old line"]}

            with patch("servers.agent_registry.send_command", new=slow_send_command):
                communicator = make_communicator(server_id, "web_1", user)
                connected, _ = await communicator.connect()
                assert connected is True

                await get_channel_layer().group_send(
                    f"logs_{server_id}",
                    {"type": "log.chunk", "container": "web_1", "lines": ["live"]},
                )
                message = await communicator.receive_json_from()
                assert message["type"] == "log_chunk"

                release.set()
                message = await communicator.receive_json_from()
                assert message["type"] == "log_batch"
                assert message["lines"] == ["old line"]

                await communicator.disconnect()

        async_to_sync(scenario)()

    @staticmethod
    async def _amake_user():
        from channels.db import database_sync_to_async

        return await database_sync_to_async(baker.make)("accounts.User")

    @staticmethod
    async def _amake_server(user):
        """A server in the user's workspace (the consumer refuses any other)."""
        from channels.db import database_sync_to_async

        server = await database_sync_to_async(baker.make)("servers.Server", workspace_id=user.workspace_id)
        return server.id

    def test_rejects_unknown_server_without_contacting_the_agent(self):
        async def scenario():
            user = await self._amake_user()
            with patch("servers.agent_registry.send_command", new=AsyncMock()) as mocked:
                communicator = make_communicator(uuid4(), "web_1", user)
                connected, code = await communicator.connect()
                assert connected is False
                assert code == 4404
                mocked.assert_not_called()

        async_to_sync(scenario)()
