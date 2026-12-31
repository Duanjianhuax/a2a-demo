"""Task state machine + storage for the A2A server.

The store keeps tasks in memory (a sqlite backend is a documented extension
point but intentionally not implemented — restart loses state, which is an
accepted trade-off for a demo; see README).

State machine (A2A v1.0.1):
    SUBMITTED -> WORKING -> COMPLETED
                          -> INPUT_REQUIRED -> WORKING -> ...
                          -> FAILED
                          -> CANCELED
                          -> REJECTED

Terminal states accept no further messages; terminal tasks cannot be canceled or
subscribed to. These rules are enforced here, not in the transport, so both the
streaming and non-streaming paths share them.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from .errors import TaskNotCancelableError, TaskNotFoundError, UnsupportedOperationError
from .schemas import (
    TERMINAL_STATES,
    Artifact,
    Message,
    Part,
    Role,
    Task,
    TaskState,
    TaskStatus,
)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def agent_message(text: str, *, task_id: str | None = None,
                  context_id: str | None = None) -> Message:
    return Message(
        messageId=new_id("msg"),
        role=Role.AGENT,
        parts=[Part(text=text)],
        contextId=context_id,
        taskId=task_id,
    )


class TaskStore:
    """In-memory task store. One process, one store."""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}

    # ---- creation / lookup ------------------------------------------------
    def create(self, context_id: str) -> Task:
        task = Task(
            id=new_id("task"),
            contextId=context_id,
            status=TaskStatus(state=TaskState.SUBMITTED, timestamp=_now()),
            artifacts=[],
            history=[],
        )
        self._tasks[task.id] = task
        return task

    def get(self, task_id: str) -> Task:
        task = self._tasks.get(task_id)
        if task is None:
            raise TaskNotFoundError(
                f"Task {task_id} not found", data={"taskId": task_id}
            )
        return task

    def get_or_none(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def list(self, *, context_id: str | None = None,
             state: TaskState | None = None) -> list[Task]:
        items = list(self._tasks.values())
        if context_id is not None:
            items = [t for t in items if t.contextId == context_id]
        if state is not None:
            items = [t for t in items if t.status.state == state]
        # most recently updated first
        items.sort(key=lambda t: t.status.timestamp or "", reverse=True)
        return items

    # ---- mutation ---------------------------------------------------------
    def transition(self, task_id: str, state: TaskState, *,
                   message: Message | None = None,
                   artifact: Artifact | None = None) -> Task:
        task = self.get(task_id)
        cur = task.status.state
        if cur in TERMINAL_STATES:
            raise UnsupportedOperationError(
                f"Task {task_id} is in terminal state {cur.value}",
                data={"taskId": task_id, "state": cur.value},
            )
        task.status = TaskStatus(state=state, message=message, timestamp=_now())
        if artifact is not None:
            if task.artifacts is None:
                task.artifacts = []
            task.artifacts.append(artifact)
        return task

    def append_history(self, task_id: str, message: Message) -> None:
        task = self.get(task_id)
        if task.history is None:
            task.history = []
        task.history.append(message)

    def set_metadata(self, task_id: str, metadata: dict) -> None:
        self.get(task_id).metadata = metadata

    def cancel(self, task_id: str) -> Task:
        task = self.get(task_id)
        cur = task.status.state
        if cur in TERMINAL_STATES:
            raise TaskNotCancelableError(
                f"Task {task_id} in state {cur.value} is not cancelable",
                data={"taskId": task_id, "state": cur.value},
            )
        task.status = TaskStatus(
            state=TaskState.CANCELED,
            message=agent_message("Canceled by client", task_id=task_id,
                                  context_id=task.contextId),
            timestamp=_now(),
        )
        return task

    # ---- views ------------------------------------------------------------
    def view(self, task_id: str, *, history_length: int | None = None,
             include_artifacts: bool = True) -> Task:
        """Return a copy suitable for the wire (honours historyLength)."""
        task = self.get(task_id)
        view = task.model_copy(deep=True)
        if not include_artifacts:
            view.artifacts = None
        if history_length is not None:
            hist = view.history or []
            if history_length == 0:
                view.history = None
            else:
                view.history = hist[-history_length:]
        return view
