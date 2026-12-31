# a2a-demo — A2A v1.0 procurement demo

A two-agent demo that implements the [Agent2Agent (A2A) protocol v1.0.1](https://a2a-protocol.org/v1.0.1/specification/)
by hand, end to end, and proves interoperability with the official `a2a-sdk`
client.

The scenario: a human asks a **procurement orchestrator** to check a supplier
quote. The orchestrator discovers a remote **quote-parser** specialist over its
Agent Card, dispatches a task, and — when the parser hits a missing field — asks
the human and resumes the *same* task. The parser does fuzzy recognition; the
orchestrator does the arithmetic in plain, auditable code.

> Narrative: the model handles fuzzy recognition; the ledger and reconciliation
> must be reproducible and auditable. A2A is what lets the specialist and the
> orchestrator be decoupled — deployed, upgraded and reused independently.

## Why this exists
A2A is the second axis of agent integration: MCP connects an agent to its tools, A2A connects agents to each other. This repo implements the v1.0 protocol by hand — server, client, state machine, error codes — instead of wrapping the official SDK, and then validates the result against that SDK, so "compatible" is a checked claim rather than a hopeful one.

## Feature status (implemented vs. roadmap, kept unambiguous)

"Implemented" means it is in the code and exercised by `make demo` / the test
suite. "Roadmap" means **not implemented** — listed only so the boundary is
explicit. No term below carries a different meaning between the two tables; each
row says which side it's on.

### Implemented (in this repo, tested)

| Capability | Detail |
|---|---|
| Agent discovery | `/.well-known/agent-card.json` with `supportedInterfaces`, `capabilities`, `skills`, `securitySchemes` |
| JSON-RPC 2.0 over HTTP | PascalCase methods: `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask` |
| SSE streaming | `SendStreamingMessage` emits `StreamResponse` frames (`task` \| `message` \| `statusUpdate` \| `artifactUpdate`); a task stream opens with the `Task` and ends on a terminal status |
| Task state machine | `SUBMITTED → WORKING → {COMPLETED \| INPUT_REQUIRED \| FAILED \| CANCELED \| REJECTED}`, with `INPUT_REQUIRED ↔ WORKING` |
| A2A error codes | `-32001 … -32009` (e.g. `-32004` when subscribing to a terminal task) |
| Version negotiation | `A2A-Version` request header; mismatch → `-32009` |
| Content model | Unified `Part` (`text \| raw \| url \| data`) with **no `kind` field** (removed in v1.0) |

### Roadmap (NOT implemented — stated so nobody assumes it works)

| Planned item | Status today |
|---|---|
| gRPC and HTTP+JSON **protocol bindings** | Not implemented; only the JSON-RPC binding exists |
| OAuth2 / mTLS / Agent Card **signature** verification | Not implemented; the only auth is a shared **API-Key** (`X-API-KEY`, optional) |
| Persistent **task store** | Not implemented; tasks live in memory and are lost on restart (SQLite is only a design note) |
| Server-initiated **push notifications** (webhooks) | Not implemented; `capabilities.pushNotifications` is `false` and push methods return `-32003` |
| Real **LLM / multimodal extractor** | Not implemented; a deterministic rule engine stands in under the same artifact contract |
| Static **HTML event viewer** (a UI) | Not implemented; the demo is CLI-only, there is no UI |

Deliberately out of scope entirely: multi-agent swarms (3+), an agent
marketplace/registry, and multi-tenant routing (a `tenant` field is threaded
through but unused).

## Layout

```
specialist/        A2A server: quote-parser (hand-written protocol)
  app.py           agent-card + JSON-RPC dispatch + SSE (FastAPI)
  tasks.py         Task state machine + in-memory store
  extractor.py     deterministic rule extractor (mock LLM)
  schemas.py       pydantic v1.0 models
  errors.py        A2A JSON-RPC error codes
orchestrator/      A2A client: procurement-orchestrator
  cli.py           three/four-act demo driver
  client.py        hand-written JSON-RPC + SSE client
  discovery.py     fetch + parse the Agent Card (no hardcoded skills)
  validate.py      exact Decimal arithmetic / reconciliation
fixtures/          complete quote + missing-tax quote
scripts/demo.sh    boot server + run all acts + strict conformance
scripts/curl_send.sh   raw curl evidence (does not use our client)
scripts/conform_check.py   strict schema check vs official proto types
tests/             state machine, JSON-RPC over a real port, SDK interop
```

## Quickstart

```bash
make install     # create .venv and install dev deps (incl. a2a-sdk for interop)
make demo        # boot :9101, run all four acts, then strict conformance
make test        # full pytest suite (includes official-SDK interop)
make lint typecheck
```

`make demo` prints a timestamped trace. Key output across the acts:

```
== ACT 1 ==  SendMessage -> COMPLETED
             artifact quote_json = {"quote": {"sku": "A-100", ...}, "confidence": {...}}
             validation ok=True total=406.80
== ACT 2 ==  SendStreamingMessage (SSE)
             Task → WORKING → artifactUpdate(partial) → artifactUpdate → COMPLETED
== ACT 3 ==  INPUT_REQUIRED (missing tax_rate) → ask human → resume same taskId → COMPLETED
== ACT 4 ==  GetTask(state=COMPLETED) ; SubscribeToTask(terminal) → -32004
== strict conformance: OK ==
```

To see raw wire evidence without our client:

```bash
make serve         # in one shell
make curl          # in another: curl the card, SendMessage, and an SSE stream
```

## How compliance is verified

Two independent checks:

1. `scripts/conform_check.py` parses the Agent Card, the `SendMessage` result,
   and **every** SSE frame's `result` with the official proto-generated message
   types **strictly** (`ignore_unknown_fields=False`). A stray or renamed field
   fails here.
2. `tests/test_interop.py` uses the **official `a2a-sdk` client** to resolve our
   card, `send_message`, stream events, and `get_task` against our server. If the
   SDK can drive it, the wire format is genuinely A2A v1.0 — not a look-alike.

Both run in CI (`.github/workflows/ci.yml`).

## Interoperability notes (real, not "assume it works")

- The v1.x SDK's `Client.send_message()` returns an async iterator of
  `StreamResponse` even for the non-streaming path; the first event carries the
  `Task`. The demo's own client returns a `Task` for `SendMessage` directly —
  both are spec-conformant; the SDK collapses them into one interface.
- The Agent Card `securitySchemes` entry uses the v1.0 `location` field (renamed
  from 0.x `in`). Using `in` fails strict parsing — a real 0.x-vs-1.0 trap we hit.

## Honest boundary

- The "Implemented" table is limited to what `make demo`, the pytest suite, and
  the two compliance checks actually exercise. If it is in the "Roadmap" table,
  it does not work today.
- The spec's single normative source is `spec/a2a.proto`. Field names and enum
  values here were taken from the proto-generated `a2a_pb2` types shipped in the
  `a2a-sdk`, and are re-checked on every run by `conform_check.py`. Where this
  README and the official schema disagree, the schema wins.

## Port note (a real setup gotcha)

`make demo` defaults to **:9101**. On a busy host a service may already hold that
port — on the machine this was built on, **MinIO Console (via docker-proxy) was
listening on 9101**, so the first `make demo` failed with an SSE connect error
because the client reached MinIO, not the A2A server. The fix is to pick a free
port; the demo and scripts honour it:

```bash
make demo PORT=9123          # scripts/demo.sh reads A2A_PORT
```

If you see "non-JSON response (HTTP 200)" or an SSE frame parse failure right
after startup, check what is on the port first:

```bash
ss -ltn "sport = :9101"
```

## License

MIT. See `LICENSE`.

