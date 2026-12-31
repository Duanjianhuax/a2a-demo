"""A2A v1.0 server for the `quote-parser` specialist agent (hand-written protocol).

This module implements, by hand, the parts of A2A v1.0.1 that a server must own:
- Agent discovery: GET /.well-known/agent-card.json
- JSON-RPC 2.0 dispatch over HTTP with PascalCase methods
- Server-Sent Events streaming for SendStreamingMessage / SubscribeToTask
- The Task state machine (SUBMITTED → WORKING → {COMPLETED | INPUT_REQUIRED | ...})
- Official error codes (-32001..-32009)
- A2A-Version header negotiation

We intentionally do NOT sit on top of the official SDK server. The SDK is used
only in tests/ to prove an ecosystem client can talk to this server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import errors as E
from .extractor import REQUIRED_FIELDS, ExtractionResult, apply_human_answer, extract
from .schemas import (
    TERMINAL_STATES,
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    Artifact,
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    Part,
    Role,
    SendMessageRequest,
    SendMessageResponse,
    StreamResponse,
    SubscribeToTaskRequest,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatusUpdateEvent,
)
from .tasks import TaskStore, agent_message, new_id

logger = logging.getLogger("specialist")

PROTOCOL_VERSION = "1.0"
RPC_PATH = "/"
CARD_PATH = "/.well-known/agent-card.json"


# --------------------------------------------------------------------------- #
# Agent card
# --------------------------------------------------------------------------- #
def build_agent_card(base_url: str) -> AgentCard:
    return AgentCard(
        name="quote-parser",
        description=(
            "Procurement quote extraction specialist. Turns free-form quote text "
            "into strict JSON (sku/spec/unit_price/qty/unit/tax_rate). Missing "
            "fields are returned as null with a confidence score; the agent never "
            "guesses a missing value and instead asks for it."
        ),
        version="1.0.0",
        supportedInterfaces=[
            AgentInterface(
                url=base_url.rstrip("/") or base_url,
                protocolBinding="JSONRPC",
                protocolVersion=PROTOCOL_VERSION,
            )
        ],
        provider=AgentProvider(organization="djh-a2a-demo", url="https://example.invalid/a2a-demo"),
        capabilities=AgentCapabilities(streaming=True, pushNotifications=False),
        defaultInputModes=["text/plain"],
        defaultOutputModes=["application/json"],
        skills=[
            AgentSkill(
                id="parse_quote",
                name="Parse procurement quote",
                description=(
                    "Extract SKU, spec, unit price, quantity, unit and tax rate from "
                    "quote text into strict JSON. Returns null + confidence for "
                    "fields that cannot be determined and asks for them via "
                    "TASK_STATE_INPUT_REQUIRED."
                ),
                tags=["procurement", "extraction", "structured-output"],
                examples=["核对这张报价单：SKU: A-100 ..."],
                inputModes=["text/plain"],
                outputModes=["application/json"],
            )
        ],
        securitySchemes={
            # v1.0 renamed the API-key location field to `location` (was `in`
            # in 0.x). StringList scopes are wrapped as {"list": [...]}.
            "apiKey": {
                "apiKeySecurityScheme": {
                    "location": "header",
                    "name": "X-API-KEY",
                    "description": "Optional API key when A2A_API_KEY is configured",
                }
            }
        },
        securityRequirements=[{"schemes": {"apiKey": {"list": []}}}],
    )


# --------------------------------------------------------------------------- #
# Run logic: an async generator that mutates the store and emits update events.
# Mutating the store as we go means GetTask polling reflects the same state the
# stream reports — one source of truth for all three transports.
# --------------------------------------------------------------------------- #
def _status_event(task: Task) -> StreamResponse:
    return StreamResponse(
        statusUpdate=TaskStatusUpdateEvent(
            taskId=task.id, contextId=task.contextId, status=task.status
        )
    )


def _artifact_event(task: Task, art: Artifact, *, append: bool, last: bool) -> StreamResponse:
    return StreamResponse(
        artifactUpdate=TaskArtifactUpdateEvent(
            taskId=task.id,
            contextId=task.contextId,
            artifact=art,
            append=append,
            lastChunk=last,
        )
    )


def _quote_artifact(result: ExtractionResult, artifact_id: str) -> Artifact:
    return Artifact(
        artifactId=artifact_id,
        name="quote_json",
        description="Structured quote extraction with per-field confidence",
        parts=[
            Part(
                data={"quote": result.data, "confidence": result.confidence},
                mediaType="application/json",
            )
        ],
    )


async def run_task(
    store: TaskStore,
    task: Task,
    user_text: str,
    *,
    is_resume: bool,
) -> AsyncIterator[StreamResponse]:
    """Drive one turn of extraction, yielding update events.

    Never raises UnsupportedOperationError for terminal tasks — callers check
    that first. Intermediate states are persisted so GetTask agrees with events.
    """
    await asyncio.sleep(0)  # cooperative yield point
    artifact_id = f"art-{task.id.split('-')[-1]}"

    if not is_resume:
        # SUBMITTED -> WORKING
        msg = agent_message("Extracting quote (segment 1/1)", task_id=task.id,
                            context_id=task.contextId)
        store.transition(task.id, TaskState.WORKING, message=msg)
        yield _status_event(task)

        await asyncio.sleep(0)
        result = extract(user_text)

        # Partial artifact (fields known so far), not persisted.
        partial = {k: v for k, v in result.data.items() if v is not None}
        partial_result = ExtractionResult(
            data=partial, confidence={k: v for k, v in result.confidence.items() if v > 0}
        )
        yield _artifact_event(task, _quote_artifact(partial_result, artifact_id + "-partial"),
                              append=False, last=False)

        if result.needs_input:
            store.set_metadata(task.id, {
                "partial_quote": result.data,
                "confidence": result.confidence,
            })
            prompts = "；".join(n["prompt"] for n in result.needs_input)
            ask = agent_message(
                f"缺少必填字段：{prompts}。请补充税率（13%/9%/6%/0%）。",
                task_id=task.id, context_id=task.contextId,
            )
            store.transition(task.id, TaskState.INPUT_REQUIRED, message=ask)
            yield _status_event(task)
            return

        # Complete on the first turn.
        art = _quote_artifact(result, artifact_id)
        store.transition(task.id, TaskState.COMPLETED,
                         message=agent_message("Quote fully extracted", task_id=task.id,
                                               context_id=task.contextId), artifact=art)
        yield _artifact_event(task, art, append=False, last=True)
        yield _status_event(task)
        return

    # ---- resume from INPUT_REQUIRED -------------------------------------
    store.transition(task.id, TaskState.WORKING,
                     message=agent_message("Applying provided field, re-validating",
                                           task_id=task.id, context_id=task.contextId))
    yield _status_event(task)
    await asyncio.sleep(0)

    meta = dict(task.metadata or {})
    partial_data = dict(meta.get("partial_quote") or {})
    confidence = dict(meta.get("confidence") or {})
    merged = apply_human_answer(partial_data, user_text)
    confidence["tax_rate"] = 1.0

    still_missing = [k for k in REQUIRED_FIELDS if merged.get(k) is None]
    if still_missing:
        store.set_metadata(task.id, {"partial_quote": merged, "confidence": confidence})
        prompts = "；".join(still_missing)
        store.transition(task.id, TaskState.INPUT_REQUIRED,
                         message=agent_message(f"仍缺少字段：{prompts}，请补充。",
                                               task_id=task.id, context_id=task.contextId))
        yield _status_event(task)
        return

    result = ExtractionResult(data=merged, confidence=confidence)
    art = _quote_artifact(result, artifact_id)
    store.transition(task.id, TaskState.COMPLETED,
                     message=agent_message("Quote fully extracted after human input",
                                           task_id=task.id, context_id=task.contextId),
                     artifact=art)
    yield _artifact_event(task, art, append=False, last=True)
    yield _status_event(task)


# --------------------------------------------------------------------------- #
# App factory
# --------------------------------------------------------------------------- #
def create_app(base_url: str | None = None, api_key: str | None = None) -> FastAPI:
    base_url = base_url or os.environ.get("A2A_BASE_URL", "http://localhost:9001")
    api_key = api_key if api_key is not None else os.environ.get("A2A_API_KEY")
    store = TaskStore()
    card = build_agent_card(base_url)

    app = FastAPI(title="quote-parser (A2A v1.0)", version="1.0.0")
    app.state.store = store
    app.state.card = card
    app.state.api_key = api_key or None

    # ---- discovery -----------------------------------------------------
    @app.get(CARD_PATH)
    async def agent_card() -> JSONResponse:
        return JSONResponse(card.model_dump(exclude_none=True))

    # ---- JSON-RPC over HTTP -------------------------------------------
    @app.post(RPC_PATH)
    async def rpc(
        request: Request,
        x_api_key: str | None = Header(default=None, alias="X-API-KEY"),
    ) -> Response:
        # Transport-level auth (HTTP), not a JSON-RPC error.
        if app.state.api_key and x_api_key != app.state.api_key:
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        # And accept the SSE Content-Type for streaming responses.
        # Version negotiation via A2A-Version header.
        a2a_version = request.headers.get("A2A-Version")
        if a2a_version is not None:
            ok, verr = _check_version(a2a_version)
            if not ok and verr is not None:
                return _error_response(None, verr)

        try:
            body = await request.json()
        except Exception:
            return _error_response(
                None, E.JSONParseError("Parse error: request body is not valid JSON")
            )

        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
            return _error_response(body.get("id") if isinstance(body, dict) else None,
                                   E.InvalidRequestError("Invalid JSON-RPC 2.0 request"))

        req_id = body.get("id")
        method = str(body.get("method"))
        params = body.get("params") or {}

        try:
            if method in ("SendStreamingMessage", "SubscribeToTask"):
                agen = _dispatch_stream(store, method, params)
                # Peek the first item so pre-stream errors become proper
                # non-streaming JSON-RPC error responses (HTTP status set).
                try:
                    first = await agen.__anext__()
                except StopAsyncIteration:
                    return _error_response(req_id, E.InternalError("empty stream"))
                except E.A2AError as exc:
                    return _error_response(req_id, exc)
                return StreamingResponse(
                    _sse(req_id, first, agen),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-store", "Connection": "keep-alive"},
                )

            result = await _dispatch_unary(store, method, params)
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except E.A2AError as exc:
            return _error_response(req_id, exc)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("unhandled error in %s", method)
            return _error_response(req_id, E.InternalError(str(exc)))

    return app


# --------------------------------------------------------------------------- #
# Version negotiation
# --------------------------------------------------------------------------- #
def _check_version(value: str) -> tuple[bool, E.A2AError | None]:
    try:
        parts = value.split(".")
        major_minor = f"{int(parts[0])}.{int(parts[1])}"
    except (ValueError, IndexError):
        return False, E.InvalidRequestError(f"Malformed A2A-Version: {value!r}")
    if major_minor == PROTOCOL_VERSION:
        return True, None
    return False, E.VersionNotSupportedError(
        f"Only A2A {PROTOCOL_VERSION} is supported, got {value}",
        data={"supported": PROTOCOL_VERSION, "requested": value},
    )


# --------------------------------------------------------------------------- #
# Unary method dispatch
# --------------------------------------------------------------------------- #
async def _dispatch_unary(store: TaskStore, method: str, params: dict) -> dict:
    if method == "SendMessage":
        req = _parse(SendMessageRequest, params)
        is_resume = _is_resume(req)
        task = await _start_or_resume(store, req)
        # Blocking semantics (returnImmediately falsy): drive the task to a
        # terminal or interrupted state, then return the final Task. A resume
        # (message.taskId set) always runs one more turn.
        if not (req.configuration and req.configuration.returnImmediately):
            async for _ in run_task(store, task, _text(req.message), is_resume=is_resume):
                pass
        return SendMessageResponse(task=store.view(task.id)).model_dump(exclude_none=True)

    if method == "GetTask":
        req = _parse(GetTaskRequest, params)
        view = store.view(req.id, history_length=req.historyLength)
        return view.model_dump(exclude_none=True)

    if method == "CancelTask":
        req = _parse(CancelTaskRequest, params)
        task = store.cancel(req.id)
        return task.model_dump(exclude_none=True)

    if method == "ListTasks":
        req = _parse(ListTasksRequest, params)
        items = store.list(context_id=req.contextId, state=req.status)
        page_size = req.pageSize or 50
        total = len(items)
        page = items[:page_size]
        resp = ListTasksResponse(
            tasks=page, nextPageToken="", pageSize=page_size, totalSize=total
        )
        dump = resp.model_dump(exclude_none=True)
        # Per spec, artifacts are omitted entirely unless includeArtifacts.
        if not req.includeArtifacts:
            for t in dump["tasks"]:
                t.pop("artifacts", None)
        return dump

    if method == "GetExtendedAgentCard":
        # No authenticated extended card configured → per spec, error unless
        # capabilities.extendedAgentCard is true (it is not).
        raise E.UnsupportedOperationError(
            "Extended agent card is not configured", data={"capability": "extendedAgentCard"}
        )

    # Push notification methods: capability is false → proper error.
    if method in (
        "CreateTaskPushNotificationConfig",
        "GetTaskPushNotificationConfig",
        "ListTaskPushNotificationConfigs",
        "DeleteTaskPushNotificationConfig",
    ):
        raise E.PushNotificationNotSupportedError(
            "Push notifications are not supported by this agent"
        )

    raise E.MethodNotFoundError(f"Unknown method: {method}")


async def _start_or_resume(store: TaskStore, req: SendMessageRequest) -> Task:
    msg = req.message
    if msg.role != Role.USER:
        raise E.InvalidParamsError("SendMessage message.role must be ROLE_USER")

    if msg.taskId:
        task = store.get(msg.taskId)  # raises TaskNotFoundError
        if task.status.state in TERMINAL_STATES:
            raise E.UnsupportedOperationError(
                f"Cannot send to task {task.id} in terminal state "
                f"{task.status.state.value}",
                data={"taskId": task.id, "state": task.status.state.value},
            )
        if task.status.state != TaskState.INPUT_REQUIRED:
            raise E.UnsupportedOperationError(
                "Task is not awaiting input",
                data={"taskId": task.id, "state": task.status.state.value},
            )
        store.append_history(task.id, msg)
        return task

    # New task. Reuse caller contextId if provided.
    ctx = msg.contextId or new_id("ctx")
    task = store.create(ctx)
    store.append_history(task.id, msg)
    return task


def _is_resume(req: SendMessageRequest) -> bool:
    return bool(req.message.taskId)


def _text(msg: Message) -> str:
    return "\n".join(p.text for p in msg.parts if p.text is not None)


def _parse(model: Any, params: dict) -> Any:
    try:
        return model.model_validate(params)
    except Exception as exc:
        raise E.InvalidParamsError(f"Invalid params for request: {exc}") from exc


# --------------------------------------------------------------------------- #
# Streaming dispatch + SSE encoding
# --------------------------------------------------------------------------- #
async def _dispatch_stream(
    store: TaskStore, method: str, params: dict
) -> AsyncIterator[StreamResponse]:
    if method == "SubscribeToTask":
        # Resubscribe to an existing task's stream. Terminal → unsupported.
        req = _parse(SubscribeToTaskRequest, params)
        task = store.get(req.id)
        if task.status.state in TERMINAL_STATES:
            raise E.UnsupportedOperationError(
                f"Cannot subscribe to terminal task {task.id}",
                data={"taskId": task.id, "state": task.status.state.value},
            )
        # First frame MUST be current Task; then (for a still-running task) we
        # simply re-emit the current status. This demo does not persist a
        # long-running task, so there are no further frames to attach to.
        yield StreamResponse(task=store.view(task.id))
        return

    if method == "SendStreamingMessage":
        req = _parse(SendMessageRequest, params)
        task = await _start_or_resume(store, req)
        is_resume = _is_resume(req)

        # Spec: a Task-lifecycle stream MUST begin with the Task object.
        yield StreamResponse(task=store.view(task.id))

        # If resuming, the task already exists; run_task continues it.
        async for frame in run_task(store, task, _text(req.message), is_resume=is_resume):
            yield frame
        return

    raise E.MethodNotFoundError(f"Unknown streaming method: {method}")


def _sse(req_id: Any, first: StreamResponse,
         rest: AsyncIterator[StreamResponse]) -> AsyncIterator[bytes]:
    async def gen() -> AsyncIterator[bytes]:
        async for frame in _chain_first(first, rest):
            payload = {"jsonrpc": "2.0", "id": req_id,
                       "result": frame.model_dump(exclude_none=True)}
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
    return gen()


async def _chain_first(first: StreamResponse,
                       rest: AsyncIterator[StreamResponse]):
    yield first
    async for item in rest:
        yield item


def _error_response(req_id: Any, exc: E.A2AError) -> JSONResponse:
    body = {"jsonrpc": "2.0", "id": req_id, "error": exc.to_error_object()}
    return JSONResponse(body, status_code=exc.http_status)


# --------------------------------------------------------------------------- #
# Convenience ASGI entrypoint: `uvicorn specialist.app:app`
# --------------------------------------------------------------------------- #
app = create_app()
