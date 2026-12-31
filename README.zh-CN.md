# a2a-demo — A2A v1.0 采购报价单演示

一个双 Agent 演示，按 [A2A 协议 v1.0.1](https://a2a-protocol.org/v1.0.1/specification/)
**手写实现**协议层，并用官方 `a2a-sdk` 客户端证明互通性。

场景：人类让**采购编排 Agent（orchestrator）**核对一张供应商报价单。编排 Agent 通过
Agent Card 发现远程的**报价单解析专家（quote-parser）**，派发任务；当解析器发现字段
缺失时，编排 Agent 向人类追问，并续接**同一个**任务。解析器做模糊识别，编排 Agent 用
纯代码做可审计的算术与口径校验。

> 核心叙事：模型负责模糊识别，账和口径必须可复现可审计；A2A 让「专家 Agent」与
> 「编排 Agent」解耦——各自独立部署、独立升级、可被复用。

## 为什么做这个
Agent 互联有两个方向：MCP 解决 Agent↔工具，A2A 解决 Agent↔Agent。这个项目不套官方 SDK，而是手写 v1.0 的服务端、客户端、状态机与错误码，再用官方 SDK 反向校验——「兼容」是跑出来的结论，不是希望。

## 功能状态（已实现 vs Roadmap，各自标明，不混淆）

「已实现」= 代码里真的有、且被 `make demo` / 测试跑过。「Roadmap」= **尚未实现**，
只为把边界写清楚。下面每个词只归一边，不出现「流式/鉴权」这种两边各表一意的含糊。

### 已实现（本仓库内，已测试）

| 能力 | 细节 |
|---|---|
| Agent 发现 | `/.well-known/agent-card.json`，含 `supportedInterfaces`、`capabilities`、`skills`、`securitySchemes` |
| JSON-RPC 2.0 over HTTP | PascalCase 方法：`SendMessage`、`SendStreamingMessage`、`GetTask`、`ListTasks`、`CancelTask`、`SubscribeToTask` |
| SSE 流式输出 | `SendStreamingMessage` 逐帧发 `StreamResponse`（`task` \| `message` \| `statusUpdate` \| `artifactUpdate`）；任务流以 `Task` 开头、以终态状态帧收尾 |
| Task 状态机 | `SUBMITTED → WORKING → {COMPLETED \| INPUT_REQUIRED \| FAILED \| CANCELED \| REJECTED}`，含 `INPUT_REQUIRED ↔ WORKING` |
| A2A 错误码 | `-32001 … -32009`（如对终态任务 `SubscribeToTask` 返回 `-32004`） |
| 版本协商 | 请求头 `A2A-Version`，不匹配返回 `-32009` |
| 内容模型 | 统一 `Part`（`text \| raw \| url \| data`），**无 `kind` 字段**（v1.0 已移除） |

### Roadmap（明确「未实现」，别当成已有）

| 规划项 | 当前状态 |
|---|---|
| gRPC 与 HTTP+JSON **协议绑定** | 未实现；只有 JSON-RPC 绑定 |
| OAuth2 / mTLS / Agent Card **签名**校验 | 未实现；唯一鉴权是可选共享 **API-Key**（`X-API-KEY`） |
| **持久化** Task 存储 | 未实现；任务在内存，重启即丢（SQLite 只是设计备注） |
| 服务端 **push 通知**（webhook） | 未实现；`capabilities.pushNotifications=false`，相关方法返回 `-32003` |
| 真实 **LLM / 多模态抽取器** | 未实现；用确定性规则引擎，artifact 契约相同 |
| **HTML 事件查看器（UI）** | 未实现（没有 UI，demo 仅 CLI） |

完全不在范围内：多 Agent 群体协作（3 个以上）、Agent 市场/注册中心、多租户（`tenant`
字段透传但未使用）。

## 目录结构

```
specialist/        A2A server：quote-parser（手写协议）
  app.py           agent-card + JSON-RPC 分发 + SSE（FastAPI）
  tasks.py         Task 状态机 + 内存存储
  extractor.py     确定性规则抽取器（mock LLM）
  schemas.py       pydantic v1.0 模型
  errors.py        A2A JSON-RPC 错误码
orchestrator/      A2A client：procurement-orchestrator
  cli.py           三/四幕演示驱动
  client.py        手写 JSON-RPC + SSE 客户端
  discovery.py     拉取并解析 Agent Card（不硬编码 skill）
  validate.py      精确 Decimal 算术/口径校验
fixtures/          完整报价单 + 缺税率报价单
scripts/demo.sh    起 server + 跑全部幕 + 严格合规校验
scripts/curl_send.sh   纯 curl 证据（不依赖自家 client）
scripts/conform_check.py   用官方 proto 类型做严格 schema 校验
tests/             状态机、真端口 JSON-RPC、官方 SDK 互通
```

## 快速开始

```bash
make install     # 建 .venv 并装开发依赖（含互通测试用的 a2a-sdk）
make demo        # 在 :9101 起 server，跑四幕，再做严格合规校验
make test        # 完整 pytest（含官方 SDK 互通测试）
make lint typecheck
```

纯 curl 看线上报文：

```bash
make serve         # 一个终端
make curl          # 另一个终端：curl 卡片、SendMessage、SSE 流
```

## 合规性如何验证

两条独立证据：

1. `scripts/conform_check.py` 用官方 proto 生成的类型**严格**解析 Agent Card、
   `SendMessage` 结果、以及**每一帧** SSE 的 `result`（`ignore_unknown_fields=False`）。
   只要字段名臆造或拼错，这里就失败。
2. `tests/test_interop.py` 用**官方 `a2a-sdk` 客户端**解析我们的卡片、`send_message`、
   流式事件、`get_task`。官方 SDK 能驱动它，才说明这是真正的 A2A 线格式，而非形似。

二者都在 CI（`.github/workflows/ci.yml`）中运行。

## 互通实测中踩到的真实差异

- v1.x 官方 SDK 的 `Client.send_message()` 对非流式路径也返回 `StreamResponse` 异步
  迭代器，首个事件带 `Task`；本 demo 自己的 client 对 `SendMessage` 直接返回 `Task`。
  两者都合规范，只是 SDK 把两种形态统一成了一个接口。
- Agent Card 的 `securitySchemes` 用 v1.0 的 `location` 字段（0.x 叫 `in`）。用 `in`
  会被严格解析拒绝——这是实打实踩到的 0.x 与 1.0 差异。

## 诚实边界

- 「已实现」表只收录 `make demo`、pytest 与两套合规校验真正跑过的东西；「Roadmap」表里
  的东西今天都不可用。
- 规范的唯一权威是 `spec/a2a.proto`。本项目的字段名与枚举值取自 `a2a-sdk` 附带的
  proto 生成类型 `a2a_pb2`，并由 `conform_check.py` 每次运行复核。若本文与官方 schema
  冲突，以官方 schema 为准。

## 端口坑（真实踩过）

`make demo` 默认用 **:9101**。在繁忙的机器上该端口可能已被占用——本项目搭建时，
**MinIO Console（docker-proxy）正监听 9101**，导致第一次 `make demo` 失败：客户端连上
了 MinIO 而不是 A2A server，报「non-JSON response (HTTP 200)」。解法是换一个空闲端口，
demo 和脚本都支持：

```bash
make demo PORT=9123          # scripts/demo.sh 读取 A2A_PORT
```

若启动后立刻出现「non-JSON response (HTTP 200)」或 SSE 帧解析失败，先看端口被谁占了：

```bash
ss -ltn "sport = :9101"
```

## 许可证

MIT，见 `LICENSE`。
