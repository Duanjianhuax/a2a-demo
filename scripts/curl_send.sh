#!/usr/bin/env bash
# Direct curl against the server, proving protocol compliance WITHOUT our client.
# Start the server first:  make serve   (listens on :9101)
set -euo pipefail
ENDPOINT="${A2A_ENDPOINT:-http://127.0.0.1:9101}"

echo "### 1) Agent Card"
curl -s "$ENDPOINT/.well-known/agent-card.json" | python -m json.tool

echo; echo "### 2) SendMessage (non-stream, complete quote)"
curl -s -X POST "$ENDPOINT" \
  -H 'Content-Type: application/json' \
  -H 'A2A-Version: 1.0' \
  -d '{
    "jsonrpc":"2.0","id":1,"method":"SendMessage",
    "params":{"message":{"messageId":"curl-1","role":"ROLE_USER",
      "parts":[{"text":"SKU: A-100\n规格: 500ml*24\n单价: 120\n数量: 3\n单位: 箱\n税率: 13%"}]}}
  }' | python -m json.tool

echo; echo "### 3) SendStreamingMessage (SSE, raw frames)"
curl -s -N -X POST "$ENDPOINT" \
  -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' \
  -d '{
    "jsonrpc":"2.0","id":2,"method":"SendStreamingMessage",
    "params":{"message":{"messageId":"curl-2","role":"ROLE_USER",
      "parts":[{"text":"SKU: B-200\n规格: 350ml\n单价: 88.5\n数量: 10\n单位: 箱"}]}}
  }'

echo; echo "### done"
