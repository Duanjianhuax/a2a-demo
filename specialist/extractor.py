"""Deterministic quote extractor (no LLM).

This stands in for a real multimodal/LLM extractor. It is rule-based on purpose:
the demo's narrative is "the model does fuzzy recognition, but the ledger and
reconciliation must be reproducible and auditable." Here the recognizer is a
transparent rule engine so the arithmetic story is fully deterministic and the
tests are stable.

Contract with the orchestrator:
- Return a strict JSON object with keys:
    sku, spec, unit_price, qty, unit, tax_rate
- A field the extractor cannot find is set to null (never guessed).
- Each field carries a per-field confidence in `confidence`.
- `needs_input` lists the fields that are still null and required, with a human
  prompt. The server turns a non-empty needs_input into TASK_STATE_INPUT_REQUIRED.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

REQUIRED_FIELDS = ("sku", "spec", "unit_price", "qty", "unit", "tax_rate")

# Aliases → canonical field. Chinese + English + common abbreviations.
_LABELS: dict[str, tuple[str, ...]] = {
    "sku": ("sku", "料号", "编号", "物料编码", "商品编码"),
    "spec": ("spec", "规格", "型号", "规格型号"),
    "unit_price": ("unit_price", "单价", "价格", "含税单价"),
    "qty": ("qty", "quantity", "数量"),
    "unit": ("unit", "单位"),
    "tax_rate": ("tax_rate", "税率", "税点"),
}

_LINE_RE = re.compile(r"^\s*([\w一-鿿 ]+?)\s*[:：]\s*(.+?)\s*$")

_TAX_HINTS = {"13%", "9%", "6%", "0%", "免税", "13", "9", "6", "0"}


@dataclass
class ExtractionResult:
    data: dict
    confidence: dict[str, float]
    needs_input: list[dict] = field(default_factory=list)


def _canonical(label: str) -> str | None:
    low = label.strip().lower()
    for key, aliases in _LABELS.items():
        if low in (a.lower() for a in aliases):
            return key
    return None


def _to_float(raw: str) -> float | None:
    cleaned = raw.replace("¥", "").replace("￥", "").replace("元", "").replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return float(m.group()) if m else None


def _to_tax_rate(raw: str) -> float | None:
    s = raw.strip()
    if s in ("免税", "免税0%"):
        return 0.0
    if "%" in s:
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", s)
        if m:
            return float(m.group(1)) / 100.0
    m = re.search(r"\d+(?:\.\d+)?", s)
    if m:
        v = float(m.group())
        return v / 100.0 if v >= 1 else v
    return None


def extract(quote_text: str) -> ExtractionResult:
    found: dict[str, object] = {k: None for k in REQUIRED_FIELDS}
    for line in quote_text.splitlines():
        m = _LINE_RE.match(line)
        if not m:
            continue
        key = _canonical(m.group(1))
        if key is None:
            continue
        val = m.group(2)
        if key == "unit_price":
            found[key] = _to_float(val)
        elif key == "qty":
            f = _to_float(val)
            found[key] = int(f) if f is not None and f.is_integer() else f
        elif key == "tax_rate":
            found[key] = _to_tax_rate(val)
        else:
            found[key] = val.strip()

    confidence: dict[str, float] = {}
    needs_input: list[dict] = []
    prompts = {
        "sku": "SKU / 料号",
        "spec": "规格 / 型号",
        "unit_price": "单价（含税，元）",
        "qty": "数量",
        "unit": "单位",
        "tax_rate": "税率（13%/9%/6%/0%）",
    }
    for k in REQUIRED_FIELDS:
        v = found[k]
        if v is None:
            confidence[k] = 0.0
            needs_input.append({"field": k, "prompt": prompts[k]})
        else:
            # Rule engine hit the explicit label → high confidence; numeric
            # fields get a small haircut so the response isn't a flat 1.0.
            confidence[k] = 0.6 if k in ("unit_price", "qty", "tax_rate") else 0.95

    return ExtractionResult(data=found, confidence=confidence, needs_input=needs_input)


def apply_human_answer(data: dict, tax_rate_raw: str) -> dict:
    """Merge a human-supplied field into an existing partial extraction.

    Only fills nulls; never overwrites an extracted value. Returns a new dict.
    """
    merged = dict(data)
    if merged.get("tax_rate") is None:
        merged["tax_rate"] = _to_tax_rate(tax_rate_raw)
    return merged
