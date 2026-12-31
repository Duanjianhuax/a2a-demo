"""Agent discovery: fetch and parse the remote agent card.

We do NOT hardcode the skill list. The orchestrator must really read
/.well-known/agent-card.json once (caching is allowed) so that a changing remote
agent is discoverable — that is the entire point of A2A.
"""

from __future__ import annotations

import httpx

from specialist.schemas import AgentCard

CARD_PATH = "/.well-known/agent-card.json"


class DiscoveryError(RuntimeError):
    pass


async def fetch_agent_card(base_url: str, *, timeout: float = 10.0) -> AgentCard:
    url = base_url.rstrip("/") + CARD_PATH
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(url)
    if resp.status_code != 200:
        raise DiscoveryError(f"GET {url} -> HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise DiscoveryError(f"{url} did not return JSON: {exc}") from exc
    return AgentCard.model_validate(data)


def has_skill(card: AgentCard, skill_id: str) -> bool:
    return any(s.id == skill_id for s in card.skills)


def rpc_endpoint(card: AgentCard) -> str:
    """Pick the JSONRPC interface URL from the card."""
    for iface in card.supportedInterfaces:
        if iface.protocolBinding == "JSONRPC":
            return iface.url
    raise DiscoveryError("No JSONRPC interface declared in agent card")
