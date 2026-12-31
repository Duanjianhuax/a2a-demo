"""Task state-machine unit tests (no HTTP)."""

from __future__ import annotations

import pytest

from specialist.errors import TaskNotCancelableError, TaskNotFoundError, UnsupportedOperationError
from specialist.schemas import TaskState
from specialist.tasks import TaskStore


def test_create_starts_submitted():
    store = TaskStore()
    task = store.create("ctx-1")
    assert task.status.state == TaskState.SUBMITTED
    assert task.artifacts == []
    assert task.history == []


def test_happy_path_to_completed():
    store = TaskStore()
    task = store.create("ctx-1")
    store.transition(task.id, TaskState.WORKING)
    store.transition(task.id, TaskState.COMPLETED)
    assert store.get(task.id).status.state == TaskState.COMPLETED


def test_input_required_then_resume():
    store = TaskStore()
    task = store.create("ctx-1")
    store.transition(task.id, TaskState.WORKING)
    store.transition(task.id, TaskState.INPUT_REQUIRED)
    store.transition(task.id, TaskState.WORKING)  # resume is allowed
    store.transition(task.id, TaskState.COMPLETED)
    assert store.get(task.id).status.state == TaskState.COMPLETED


@pytest.mark.parametrize("terminal", [
    TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED, TaskState.REJECTED,
])
def test_terminal_is_frozen(terminal):
    store = TaskStore()
    task = store.create("ctx-1")
    store.transition(task.id, terminal)
    with pytest.raises(UnsupportedOperationError):
        store.transition(task.id, TaskState.WORKING)


def test_cancel_moves_to_canceled():
    store = TaskStore()
    task = store.create("ctx-1")
    store.transition(task.id, TaskState.WORKING)
    store.cancel(task.id)
    assert store.get(task.id).status.state == TaskState.CANCELED


@pytest.mark.parametrize("terminal", [TaskState.COMPLETED, TaskState.CANCELED])
def test_cannot_cancel_terminal(terminal):
    store = TaskStore()
    task = store.create("ctx-1")
    store.transition(task.id, terminal)
    with pytest.raises(TaskNotCancelableError):
        store.cancel(task.id)


def test_missing_task_raises():
    store = TaskStore()
    with pytest.raises(TaskNotFoundError):
        store.get("nope")


def test_list_filters_by_context_and_state():
    store = TaskStore()
    a = store.create("ctx-A")
    b = store.create("ctx-B")
    store.transition(a.id, TaskState.WORKING)
    assert {t.id for t in store.list(context_id="ctx-A")} == {a.id}
    assert {t.id for t in store.list(state=TaskState.SUBMITTED)} == {b.id}


def test_view_honours_history_length():
    from specialist.tasks import agent_message

    store = TaskStore()
    task = store.create("ctx-1")
    for i in range(3):
        store.append_history(task.id, agent_message(f"m{i}"))
    assert len(store.view(task.id, history_length=2).history or []) == 2
    assert store.view(task.id, history_length=0).history is None
