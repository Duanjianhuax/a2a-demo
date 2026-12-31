"""Protocol-level data models for the hand-written A2A v1.0 server/client.

Method names, field names and enum values follow the A2A v1.0.1 specification
(proto-derived ProtoJSON). We deliberately do NOT depend on the official SDK
here: the whole point of this demo is to implement the wire protocol by hand, so
that every byte on the wire is something this repo chose rather than something a
library decided. The official SDK is only pulled in by tests/conform to verify
interoperability.

Key v1.0 facts encoded below (see README "Protocol compliance"):
- JSON-RPC methods are PascalCase: SendMessage / SendStreamingMessage / ...
- Task states are SCREAMING_SNAKE_CASE with the TASK_STATE_ prefix
- Part is a unified object (text | raw | url | data). There is NO `kind` field;
  adding one is a 0.x tell.
- Streaming wraps payloads in StreamResponse with exactly one oneof member:
  task | message | statusUpdate | artifactUpdate
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
class TaskState(StrEnum):
    SUBMITTED = "TASK_STATE_SUBMITTED"
    WORKING = "TASK_STATE_WORKING"
    COMPLETED = "TASK_STATE_COMPLETED"
    FAILED = "TASK_STATE_FAILED"
    CANCELED = "TASK_STATE_CANCELED"
    INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
    REJECTED = "TASK_STATE_REJECTED"
    AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"


TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED, TaskState.REJECTED}
)
INTERRUPTED_STATES: frozenset[TaskState] = frozenset(
    {TaskState.INPUT_REQUIRED, TaskState.AUTH_REQUIRED}
)


class Role(StrEnum):
    USER = "ROLE_USER"
    AGENT = "ROLE_AGENT"


# --------------------------------------------------------------------------- #
# Content primitives
# --------------------------------------------------------------------------- #
class Part(BaseModel):
    """Unified Part. One of text/raw/url/data carries the content.

    `data` holds structured JSON (a DataPart); it is how the parser returns the
    strict quote object. Missing fields appear as JSON null inside `data`.
    """

    text: str | None = None
    raw: str | None = None  # base64
    url: str | None = None
    data: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    filename: str | None = None
    mediaType: str | None = None


class Message(BaseModel):
    messageId: str
    role: Role
    parts: list[Part]
    contextId: str | None = None
    taskId: str | None = None
    metadata: dict[str, Any] | None = None
    extensions: list[str] | None = None
    referenceTaskIds: list[str] | None = None


class Artifact(BaseModel):
    artifactId: str
    parts: list[Part]
    name: str | None = None
    description: str | None = None
    metadata: dict[str, Any] | None = None
    extensions: list[str] | None = None


# --------------------------------------------------------------------------- #
# Task
# --------------------------------------------------------------------------- #
class TaskStatus(BaseModel):
    state: TaskState
    message: Message | None = None
    timestamp: str | None = None


class Task(BaseModel):
    id: str
    contextId: str
    status: TaskStatus
    artifacts: list[Artifact] | None = None
    history: list[Message] | None = None
    metadata: dict[str, Any] | None = None


# --------------------------------------------------------------------------- #
# Streaming wrappers (StreamResponse oneof + update events)
# --------------------------------------------------------------------------- #
class TaskStatusUpdateEvent(BaseModel):
    taskId: str
    contextId: str
    status: TaskStatus
    metadata: dict[str, Any] | None = None


class TaskArtifactUpdateEvent(BaseModel):
    taskId: str
    contextId: str
    artifact: Artifact
    append: bool | None = None
    lastChunk: bool | None = None
    metadata: dict[str, Any] | None = None


class StreamResponse(BaseModel):
    """Exactly one of these is set per SSE frame."""

    task: Task | None = None
    message: Message | None = None
    statusUpdate: TaskStatusUpdateEvent | None = None
    artifactUpdate: TaskArtifactUpdateEvent | None = None

    def oneof(self) -> str | None:
        set_fields = [k for k in ("task", "message", "statusUpdate", "artifactUpdate")
                      if getattr(self, k) is not None]
        return set_fields[0] if len(set_fields) == 1 else None


# --------------------------------------------------------------------------- #
# Requests / responses
# --------------------------------------------------------------------------- #
class SendMessageConfiguration(BaseModel):
    acceptedOutputModes: list[str] | None = None
    historyLength: int | None = None
    returnImmediately: bool | None = None


class SendMessageRequest(BaseModel):
    message: Message
    configuration: SendMessageConfiguration | None = None
    metadata: dict[str, Any] | None = None
    tenant: str | None = None


class SendMessageResponse(BaseModel):
    """Result for SendMessage: exactly one of task|message."""

    task: Task | None = None
    message: Message | None = None


class GetTaskRequest(BaseModel):
    id: str
    historyLength: int | None = None
    tenant: str | None = None


class ListTasksRequest(BaseModel):
    contextId: str | None = None
    status: TaskState | None = None
    pageSize: int | None = None
    pageToken: str | None = None
    includeArtifacts: bool | None = None
    tenant: str | None = None


class ListTasksResponse(BaseModel):
    tasks: list[Task]
    nextPageToken: str = ""
    pageSize: int
    totalSize: int


class CancelTaskRequest(BaseModel):
    id: str
    metadata: dict[str, Any] | None = None
    tenant: str | None = None


class SubscribeToTaskRequest(BaseModel):
    id: str
    tenant: str | None = None


# --------------------------------------------------------------------------- #
# Agent Card
# --------------------------------------------------------------------------- #
ProtocolBinding = Literal["JSONRPC", "GRPC", "HTTP+JSON"]


class AgentProvider(BaseModel):
    organization: str
    url: str


class AgentInterface(BaseModel):
    url: str
    protocolBinding: ProtocolBinding
    protocolVersion: str
    tenant: str | None = None


class AgentCapabilities(BaseModel):
    streaming: bool = False
    pushNotifications: bool = False
    extendedAgentCard: bool | None = None


class AgentSkill(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    inputModes: list[str] | None = None
    outputModes: list[str] | None = None


class AgentCard(BaseModel):
    name: str
    description: str
    version: str
    supportedInterfaces: list[AgentInterface]
    provider: AgentProvider
    capabilities: AgentCapabilities
    defaultInputModes: list[str] = Field(default_factory=lambda: ["text/plain"])
    defaultOutputModes: list[str] = Field(default_factory=lambda: ["application/json"])
    skills: list[AgentSkill]
    securitySchemes: dict[str, Any] | None = None
    securityRequirements: list[dict[str, Any]] | None = None
