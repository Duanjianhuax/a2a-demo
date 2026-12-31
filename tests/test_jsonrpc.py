"""Protocol-level tests against the live server (real uvicorn on a real port).

Covers what only the wire can prove:
- PascalCase methods, `kind`-free parts, SCREAMING_SNAKE task states
- official error codes
- SSE framing (Task first, terminal status last)
- version negotiation header
- multi-turn INPUT_REQUIRED resume on the same task
"""

from __future__ import annotations

import json

import httpx
import pytest

COMPLETE_QUOTE = (
    "SKU: A-100\n规格: 500ml*24\n单价: 120\n数量: 3\n单位: 箱\n税率: 13%"
)
MISSING_TAX_QUOTE = "SKU: B-200\n规格: 350ml\n单价: 88.5\n数量: 10\n单位: 箱"


def rpc(method: str, params: dict, *, req_id: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}


def user_msg(text: str, *, task_id=None, context_id=None, mid="m-1") -> dict:
    m = {"messageId": mid, "role": "ROLE_USER", "parts": [{"text": text}]}
    if task_id:
        m["taskId"] = task_id
    if context_id:
        m["contextId"] = context_id
    return {k: v for k, v in m.items() if v is not None}


@pytest.mark.asyncio
async def test_agent_card_shape(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(server_url + "/.well-known/agent-card.json")
    assert r.status_code == 200
    card = r.json()
    assert card["name"] == "quote-parser"
    assert card["capabilities"]["streaming"] is True
    iface = card["supportedInterfaces"][0]
    assert iface["protocolBinding"] == "JSONRPC"
    assert iface["protocolVersion"] == "1.0"
    assert card["skills"][0]["id"] == "parse_quote"


@pytest.mark.asyncio
async def test_send_message_completes_and_has_no_kind(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc(
            "SendMessage", {"message": user_msg(COMPLETE_QUOTE)}))
    body = r.json()
    assert "error" not in body, body
    task = body["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    art = task["artifacts"][0]
    assert art["name"] == "quote_json"
    part = art["parts"][0]
    assert "kind" not in part, "v1.0 removed the Part.kind discriminator"
    assert part["data"]["quote"]["tax_rate"] == 0.13


@pytest.mark.asyncio
async def test_input_required_then_resume(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r1 = await c.post(server_url + "/", json=rpc(
            "SendMessage", {"message": user_msg(MISSING_TAX_QUOTE, mid="m-1")}))
        task = r1.json()["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        tid, ctx = task["id"], task["contextId"]

        r2 = await c.post(server_url + "/", json=rpc(
            "SendMessage",
            {"message": user_msg("13%", task_id=tid, context_id=ctx, mid="m-2")},
            req_id=2))
        task2 = r2.json()["result"]["task"]
        assert task2["id"] == tid
        assert task2["status"]["state"] == "TASK_STATE_COMPLETED"


@pytest.mark.asyncio
async def test_unknown_method_returns_method_not_found(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc("message/send", {}))
    body = r.json()
    assert body["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_get_missing_task_returns_task_not_found(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc("GetTask", {"id": "does-not-exist"}))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == -32001


@pytest.mark.asyncio
async def test_cancel_terminal_returns_not_cancelable(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc(
            "SendMessage", {"message": user_msg(COMPLETE_QUOTE)}))
        tid = r.json()["result"]["task"]["id"]
        rc = await c.post(server_url + "/", json=rpc("CancelTask", {"id": tid}, req_id=2))
    assert rc.status_code == 400
    assert rc.json()["error"]["code"] == -32002


@pytest.mark.asyncio
async def test_subscribe_terminal_unsupported(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc(
            "SendMessage", {"message": user_msg(COMPLETE_QUOTE)}))
        tid = r.json()["result"]["task"]["id"]
        rs = await c.post(server_url + "/", json=rpc("SubscribeToTask", {"id": tid}, req_id=2))
    assert rs.status_code == 400
    assert rs.json()["error"]["code"] == -32004


@pytest.mark.asyncio
async def test_wrong_version_header_rejected(server_url):
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(server_url + "/", json=rpc("GetTask", {"id": "x"}),
                         headers={"A2A-Version": "2.0"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32009


@pytest.mark.asyncio
async def test_streaming_sse_framing(server_url):
    frames = []
    async with httpx.AsyncClient(timeout=15) as c:
        async with c.stream("POST", server_url + "/", json=rpc(
                "SendStreamingMessage", {"message": user_msg(COMPLETE_QUOTE)})) as resp:
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    frames.append(json.loads(line[len("data:"):].strip()))
    kinds = []
    for f in frames:
        assert "error" not in f, f
        res = f["result"]
        present = [k for k in ("task", "message", "statusUpdate", "artifactUpdate")
                   if k in res]
        assert len(present) == 1, f"StreamResponse must have exactly one member: {res}"
        kinds.append(present[0])
    # Stream MUST begin with a Task and end on a terminal status update.
    assert kinds[0] == "task"
    assert kinds[-1] == "statusUpdate"
    assert frames[-1]["result"]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
