"""Hand-written A2A v1.0 JSON-RPC + SSE client.

This is the *client* half of the protocol, written by hand (not the SDK) so the
orchestrator can be explained without hand-waving. It speaks:
- SendMessage (blocking) → SendMessageResponse {task|message}
- SendStreamingMessage (SSE) → StreamResponse frames
- GetTask / CancelTask / SubscribeToTask / ListTasks
- A2A-Version header on every request
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from itertools import count
from typing import Any

import httpx

from specialist.schemas import (
    CancelTaskRequest,
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    StreamResponse,
    Task,
    TaskState,
)

PROTOCOL_VERSION = "1.0"


class RPCError(RuntimeError):
    """A JSON-RPC error returned by the remote agent."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data


class A2AClient:
    def __init__(
        self,
        endpoint: str,
        *,
        api_key: str | None = None,
        timeout: float = 30.0,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = endpoint
        self._ids = count(1)
        self._owns_http = http is None
        headers = {"A2A-Version": PROTOCOL_VERSION, "Content-Type": "application/json"}
        if api_key:
            headers["X-API-KEY"] = api_key
        self.http = http or httpx.AsyncClient(headers=headers, timeout=timeout)
        if http is not None:
            self.http.headers.update(headers)

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()

    async def __aenter__(self) -> A2AClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ---- RPC plumbing ----------------------------------------------------
    def _envelope(self, method: str, params: dict) -> dict:
        return {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}

    def _raise_on_error(self, payload: dict) -> None:
        if "error" in payload:
            err = payload["error"]
            data = None
            raw = err.get("data")
            if isinstance(raw, list):
                for d in raw:
                    if isinstance(d, dict) and d.get("@type", "").endswith("google.rpc.ErrorInfo"):
                        data = d.get("metadata")
                        break
            raise RPCError(err.get("code", -32603), err.get("message", ""), data)

    async def _call(self, method: str, params: dict) -> dict:
        resp = await self.http.post(self.endpoint, json=self._envelope(method, params))
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RPCError(-32603, f"non-JSON response (HTTP {resp.status_code})") from exc
        self._raise_on_error(payload)
        return payload["result"]

    # ---- typed operations -----------------------------------------------
    def _user_message(self, text: str, *, task_id: str | None = None,
                      context_id: str | None = None, message_id: str) -> Message:
        return Message(
            messageId=message_id,
            role=Role.USER,
            parts=[Part(text=text)],
            taskId=task_id,
            contextId=context_id,
        )

    async def send_message(
        self,
        text: str,
        *,
        task_id: str | None = None,
        context_id: str | None = None,
        message_id: str = "msg-client-1",
    ) -> Task | Message:
        req = SendMessageRequest(
            message=self._user_message(text, task_id=task_id, context_id=context_id,
                                       message_id=message_id)
        )
        result = await self._call("SendMessage", req.model_dump(exclude_none=True))
        if "task" in result and result["task"] is not None:
            return Task.model_validate(result["task"])
        return Message.model_validate(result["message"])

    async def send_streaming(
        self,
        text: str,
        *,
        message_id: str = "msg-client-stream-1",
    ) -> AsyncIterator[StreamResponse]:
        req = SendMessageRequest(
            message=self._user_message(text, message_id=message_id)
        )
        body = self._envelope("SendStreamingMessage", req.model_dump(exclude_none=True))
        async with self.http.stream("POST", self.endpoint, json=body) as resp:
            ctype = resp.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                # Error came back as plain JSON-RPC, not a stream.
                payload = await resp.aread()
                await resp.aclose()
                try:
                    data = json.loads(payload)
                except ValueError as exc:
                    raise RPCError(-32603, f"unexpected non-SSE response: {payload[:120]!r}") from exc
                self._raise_on_error(data)
                raise RPCError(-32603, "expected a stream but got a single response")
            async for frame in _iter_sse_json(resp):
                self._raise_on_error(frame)
                yield StreamResponse.model_validate(frame["result"])

    async def get_task(self, task_id: str, *, history_length: int | None = None) -> Task:
        req = GetTaskRequest(id=task_id, historyLength=history_length)
        result = await self._call("GetTask", req.model_dump(exclude_none=True))
        return Task.model_validate(result)

    async def cancel_task(self, task_id: str) -> Task:
        req = CancelTaskRequest(id=task_id)
        result = await self._call("CancelTask", req.model_dump(exclude_none=True))
        return Task.model_validate(result)

    async def subscribe(self, task_id: str) -> AsyncIterator[StreamResponse]:
        params = {"id": task_id}
        body = self._envelope("SubscribeToTask", params)
        async with self.http.stream("POST", self.endpoint, json=body) as resp:
            ctype = resp.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                payload = await resp.aread()
                await resp.aclose()
                data = json.loads(payload)
                self._raise_on_error(data)
                return
            async for frame in _iter_sse_json(resp):
                self._raise_on_error(frame)
                yield StreamResponse.model_validate(frame["result"])


async def _iter_sse_json(resp: httpx.Response) -> AsyncIterator[dict]:
    """Yield the parsed JSON object after each `data:` line in an SSE stream.

    We follow the SSE framing ourselves instead of using httpx-sse so the wire
    detail is visible: blank line terminates an event; `data:` lines concatenate
    with `\\n`; comment lines (`:`) are ignored.
    """
    data_lines: list[str] = []
    async for line in resp.aiter_lines():
        if line == "":
            if data_lines:
                blob = "\n".join(data_lines)
                data_lines = []
                try:
                    yield json.loads(blob)
                except ValueError as exc:
                    raise RPCError(-32700, f"bad SSE data payload: {exc}") from exc
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            val = line[len("data:"):]
            if val.startswith(" "):
                val = val[1:]
            data_lines.append(val)
    if data_lines:  # stream ended without a trailing blank line
        yield json.loads("\n".join(data_lines))


def is_interrupted(task: Task) -> bool:
    return task.status.state in (TaskState.INPUT_REQUIRED, TaskState.AUTH_REQUIRED)
