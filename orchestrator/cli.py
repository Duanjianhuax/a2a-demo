"""procurement-orchestrator CLI — drives the three-act A2A demo.

Usage:
    python -m orchestrator.cli --demo           # run all acts (this is what `make demo` uses)
    python -m orchestrator.cli "核对这张报价单"  # ad-hoc single goal using the complete fixture

The orchestrator:
- discovers the remote agent via its Agent Card (never hardcodes skills),
- dispatches a task over A2A JSON-RPC,
- when the specialist interrupts with TASK_STATE_INPUT_REQUIRED, asks the human
  and resumes the SAME task (taskId + contextId),
- then validates the returned JSON with deterministic code (orchestrator.validate)
  and emits a validation-report artifact.

All output is timestamped and names the A2A event so the demo reads like a trace.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

from specialist.schemas import Task, TaskState

from .client import A2AClient, RPCError
from .discovery import DiscoveryError, fetch_agent_card, has_skill, rpc_endpoint
from .validate import validate_quote

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SKILL_ID = "parse_quote"


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def log(actor: str, msg: str) -> None:
    print(f"[{_ts()}] {actor:<24} {msg}", flush=True)


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _find_quote_json(task: Task) -> dict | None:
    if not task.artifacts:
        return None
    for art in task.artifacts:
        if art.name != "quote_json":
            continue
        for part in art.parts:
            if part.data and "quote" in part.data:
                return part.data
    return None


async def _resolve(endpoint: str) -> str:
    log("orchestrator", f"GET {endpoint.rstrip('/')}/.well-known/agent-card.json")
    try:
        card = await fetch_agent_card(endpoint)
    except DiscoveryError as exc:
        log("orchestrator", f"discovery FAILED: {exc}")
        raise SystemExit(2) from exc
    skills = ", ".join(s.id for s in card.skills)
    log("orchestrator", f"discovered agent '{card.name}' skills=[{skills}]")
    if not has_skill(card, SKILL_ID):
        log("orchestrator", f"remote agent lacks skill '{SKILL_ID}' — abort")
        raise SystemExit(2)
    url = rpc_endpoint(card)
    log("orchestrator", f"JSONRPC interface = {url}")
    return url


async def act1_nonstream(endpoint: str) -> None:
    log("== ACT 1 ==", "non-streaming SendMessage")
    rpc = await _resolve(endpoint)
    quote = _load("quote_complete.txt")
    async with A2AClient(rpc) as client:
        log("orchestrator", "SendMessage -> quote-parser")
        result = await client.send_message(quote, message_id="act1-msg")
        if not isinstance(result, Task):
            log("orchestrator", "unexpected direct Message response")
            return
        log("quote-parser", f"task {result.id} final state = {result.status.state.value}")
        data = _find_quote_json(result)
        log("orchestrator", f"artifact quote_json = {json.dumps(data, ensure_ascii=False)}")
        if data:
            report = validate_quote(data["quote"])
            log("orchestrator",
                f"validation ok={report.ok} total={report.computed.get('total')}")
            for c in report.checks:
                mark = "OK " if c.ok else "FAIL"
                log("orchestrator", f"  [{mark}] {c.name}: {c.detail}")


async def act2_stream(endpoint: str) -> None:
    log("== ACT 2 ==", "streaming SendStreamingMessage (SSE)")
    rpc = await _resolve(endpoint)
    quote = _load("quote_complete.txt")
    async with A2AClient(rpc) as client:
        log("orchestrator", "SendStreamingMessage -> quote-parser")
        async for frame in client.send_streaming(quote):
            if frame.statusUpdate:
                st = frame.statusUpdate.status
                m = st.message.parts[0].text if st.message and st.message.parts else ""
                log("frame", f"TaskStatusUpdateEvent state={st.state.value} {m!r}")
            elif frame.artifactUpdate:
                names = [p.data.get("quote") for p in frame.artifactUpdate.artifact.parts if p.data]
                log("frame", f"TaskArtifactUpdateEvent artifact={frame.artifactUpdate.artifact.name}")
                if names and names[0]:
                    log("frame", f"  partial quote keys={list(names[0].keys())}")
            elif frame.task:
                log("frame", f"Task state={frame.task.status.state.value}")


async def act3_input_required(endpoint: str, human_answer: str = "13%") -> None:
    log("== ACT 3 ==", "INPUT_REQUIRED multi-turn (missing tax rate)")
    rpc = await _resolve(endpoint)
    quote = _load("quote_missing_tax.txt")
    async with A2AClient(rpc) as client:
        log("orchestrator", "SendMessage -> quote-parser (quote lacks tax_rate)")
        task = await client.send_message(quote, message_id="act3-msg1")
        assert isinstance(task, Task)
        log("quote-parser", f"task {task.id} state = {task.status.state.value}")
        if task.status.state != TaskState.INPUT_REQUIRED:
            log("orchestrator", "expected INPUT_REQUIRED; aborting act 3")
            return
        ask = task.status.message.parts[0].text if task.status.message else ""
        log("quote-parser", f"asks: {ask}")
        # Human answers (terminal prompt, or preset in demo automation).
        if sys.stdin.isatty():
            try:
                human_answer = input(f"[{_ts()}] human> 提供税率 (回车默认 {human_answer}): ").strip() or human_answer
            except EOFError:
                pass
        log("orchestrator", f"human supplies tax_rate = {human_answer!r}")
        log("orchestrator", f"SendMessage resume taskId={task.id} contextId={task.contextId}")
        task2 = await client.send_message(
            human_answer, task_id=task.id, context_id=task.contextId,
            message_id="act3-msg2",
        )
        assert isinstance(task2, Task)
        log("quote-parser", f"task {task2.id} state = {task2.status.state.value}")
        data = _find_quote_json(task2)
        log("orchestrator", f"completed quote = {json.dumps(data, ensure_ascii=False)}")
        if data:
            report = validate_quote(data["quote"])
            log("orchestrator", f"validation ok={report.ok} total={report.computed.get('total')}")


async def act4_lifecycle(endpoint: str) -> None:
    log("== ACT 4 ==", "GetTask / CancelTask / SubscribeToTask(terminal)")
    rpc = await _resolve(endpoint)
    async with A2AClient(rpc) as client:
        # Create a completed task, then GetTask and subscribe.
        task = await client.send_message(_load("quote_complete.txt"), message_id="act4-msg")
        assert isinstance(task, Task)
        got = await client.get_task(task.id)
        log("orchestrator", f"GetTask {task.id} -> state={got.status.state.value} "
                            f"artifacts={len(got.artifacts or [])}")
        try:
            async for _ in client.subscribe(task.id):
                pass
            log("orchestrator", "subscribe on terminal task unexpectedly succeeded")
        except RPCError as exc:
            log("quote-parser", f"SubscribeToTask terminal -> error {exc.code} ({exc.message})")


async def run_demo(endpoint: str) -> None:
    await act1_nonstream(endpoint)
    await act2_stream(endpoint)
    await act3_input_required(endpoint)
    await act4_lifecycle(endpoint)
    log("== DONE ==", "all acts complete")


async def run_single(endpoint: str, goal: str) -> None:
    rpc = await _resolve(endpoint)
    async with A2AClient(rpc) as client:
        log("orchestrator", f"goal: {goal}")
        task = await client.send_message(_load("quote_complete.txt"), message_id="single-msg")
        assert isinstance(task, Task)
        log("quote-parser", f"state = {task.status.state.value}")
        data = _find_quote_json(task)
        if data:
            report = validate_quote(data["quote"])
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchestrator")
    parser.add_argument("goal", nargs="?", default="核对这张报价单")
    parser.add_argument("--endpoint", default="http://localhost:9001")
    parser.add_argument("--demo", action="store_true", help="run all four acts")
    args = parser.parse_args(argv)

    try:
        if args.demo:
            asyncio.run(run_demo(args.endpoint))
        else:
            asyncio.run(run_single(args.endpoint, args.goal))
    except RPCError as exc:
        print(f"RPC error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
