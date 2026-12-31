"""Interop: drive our hand-written server with the OFFICIAL a2a-sdk client.

This is the hard evidence that what we implemented is understood by the
ecosystem — not a bespoke API that merely looks A2A-shaped. If the SDK can
resolve our card, SendMessage, stream, and GetTask against our server, then our
wire format is genuinely A2A v1.0 compatible.

The SDK is a test-only dependency (see pyproject [dev]). Import is guarded so
the rest of the suite runs even if it is not installed.

Note on the SDK's client API in v1.x: `Client.send_message()` always returns an
async iterator of `StreamResponse`. The first event carries the Task; later
events are status/artifact updates. So "final state" is read from the last
status-update event, and the task id from the first task event — not from the
last event illustratively.
"""

from __future__ import annotations

import pytest

pytest.importorskip("a2a", reason="official a2a-sdk not installed (test-only dep)")

import httpx  # noqa: E402
from a2a.client.client import ClientConfig  # noqa: E402
from a2a.client.client_factory import ClientFactory  # noqa: E402
from a2a.types import TaskState, a2a_pb2  # noqa: E402

COMPLETE_QUOTE = "SKU: SDK-1\n规格: sdk\n单价: 100\n数量: 2\n单位: 箱\n税率: 13%"


async def _client(server_url: str):
    http = httpx.AsyncClient(timeout=15)
    factory = ClientFactory(ClientConfig(streaming=True, polling=False, httpx_client=http))
    client = await factory.create_from_url(server_url)
    return client, http


async def _collect(client, text: str) -> list:
    req = a2a_pb2.SendMessageRequest()
    req.message.message_id = "sdk-1"
    req.message.role = a2a_pb2.ROLE_USER
    req.message.parts.add().text = text
    return [event async for event in client.send_message(req)]


def _task_id_and_final_state(events: list) -> tuple[str, object]:
    task_id = ""
    final_state = None
    for e in events:
        if e.HasField("task"):
            if not task_id:
                task_id = e.task.id
            final_state = e.task.status.state
        elif e.HasField("status_update"):
            final_state = e.status_update.status.state
    return task_id, final_state


@pytest.mark.asyncio
async def test_sdk_resolves_card_and_sends(server_url):
    client, http = await _client(server_url)
    try:
        assert client._card.name == "quote-parser"  # resolved from our card
        events = await _collect(client, COMPLETE_QUOTE)
        assert events, "SDK client produced no events"
        # First event must be a Task (SDK parsed our StreamResponse.task).
        assert events[0].HasField("task")
        task_id, final_state = _task_id_and_final_state(events)
        assert task_id
        assert final_state == TaskState.TASK_STATE_COMPLETED
    finally:
        await client.close()
        await http.aclose()


@pytest.mark.asyncio
async def test_sdk_sees_artifact_from_our_server(server_url):
    client, http = await _client(server_url)
    try:
        events = await _collect(client, COMPLETE_QUOTE)
        seen_artifact = any(
            e.HasField("artifact_update") and e.artifact_update.artifact.name == "quote_json"
            for e in events
        )
        seen_status = any(e.HasField("status_update") for e in events)
        assert seen_artifact and seen_status
    finally:
        await client.close()
        await http.aclose()


@pytest.mark.asyncio
async def test_sdk_get_task_roundtrip(server_url):
    client, http = await _client(server_url)
    try:
        events = await _collect(client, COMPLETE_QUOTE)
        task_id, _ = _task_id_and_final_state(events)
        got = await client.get_task(a2a_pb2.GetTaskRequest(id=task_id))
        assert got.id == task_id
        assert got.status.state == TaskState.TASK_STATE_COMPLETED
        assert got.artifacts and got.artifacts[0].name == "quote_json"
        # The structured data survived the SDK's ProtoJSON round-trip. `data` is
        # a google.protobuf.Value; convert to a plain dict to assert on it.
        from google.protobuf import json_format
        data = json_format.MessageToDict(got.artifacts[0].parts[0])["data"]
        assert data["quote"]["unit_price"] == 100
        assert abs(data["quote"]["tax_rate"] - 0.13) < 1e-9
    finally:
        await client.close()
        await http.aclose()
