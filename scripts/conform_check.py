"""Strict conformance check against the official A2A v1.0.1 JSON schema.

Unlike tests/test_interop.py (which uses the lenient SDK client), this script
parses every protocol object *strictly* (ignore_unknown_fields=False) using the
official proto-generated message types. If we invented a field, renamed a field,
or emitted a stray `kind`, strict parsing fails here.

What it validates:
- /.well-known/agent-card.json  →  a2a_pb2.AgentCard
- SendMessage result            →  a2a_pb2.SendMessageResponse
- every SendStreamingMessage SSE frame's `result`  →  a2a_pb2.StreamResponse

It does NOT validate SSE framing byte-for-byte (that is covered by the SDK
client interop test); it validates the *payload schema* of each frame.

Requires a running server. Usage:
    python scripts/conform_check.py --endpoint http://127.0.0.1:9101
Exit code 0 = conformant, non-zero = violations printed to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import httpx
from a2a.types import a2a_pb2
from google.protobuf import json_format

CARD_PATH = "/.well-known/agent-card.json"


def _strict_parse(payload: dict, message: object, label: str) -> list[str]:
    """Return a list of violations (empty == conformant)."""
    try:
        json_format.ParseDict(payload, message)  # strict: unknown fields error
    except Exception as exc:  # ParseError
        return [f"{label}: {exc}"]
    return []


def _query(goal: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "conform-1",
                "role": "ROLE_USER",
                "parts": [{"text": goal}],
            }
        },
    }


async def run(endpoint: str) -> list[str]:
    problems: list[str] = []
    base = endpoint.rstrip("/")

    async with httpx.AsyncClient(timeout=20) as client:
        # 1) Agent card
        r = await client.get(base + CARD_PATH)
        if r.status_code != 200:
            return [f"agent card HTTP {r.status_code}"]
        problems += _strict_parse(r.json(), a2a_pb2.AgentCard(), "agent-card")

        # 2) SendMessage result
        r = await client.post(base, json=_query(
            "SKU: Z-1\n规格: test\n单价: 9.9\n数量: 1\n单位: 个\n税率: 6%"))
        body = r.json()
        if "error" in body:
            return problems + [f"SendMessage error: {body['error']}"]
        problems += _strict_parse(body["result"], a2a_pb2.SendMessageResponse(),
                                   "SendMessage.result")

        # 3) Streaming frames
        stream_body = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "SendStreamingMessage",
            "params": {
                "message": {
                    "messageId": "conform-2",
                    "role": "ROLE_USER",
                    "parts": [{"text": "SKU: Z-2\n规格: s\n单价: 5\n数量: 2\n单位: 个\n税率: 0%"}],
                }
            },
        }
        async with client.stream("POST", base, json=stream_body) as resp:
            if resp.status_code != 200:
                problems.append(f"stream HTTP {resp.status_code}")
            else:
                idx = 0
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    frame = json.loads(line[len("data:"):].strip())
                    if "error" in frame:
                        problems.append(f"stream frame {idx} error: {frame['error']}")
                        idx += 1
                        continue
                    problems += _strict_parse(
                        frame["result"], a2a_pb2.StreamResponse(), f"stream.frame[{idx}].result"
                    )
                    idx += 1

    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:9101")
    args = ap.parse_args()
    problems = asyncio.run(run(args.endpoint))
    if problems:
        print("CONFORMANCE FAILED:", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
        return 1
    print("CONFORMANCE OK — agent card + SendMessage + all SSE frames parse strictly "
          "against the official A2A v1.0.1 schema.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
