"""Deterministic quote validation: arithmetic + reconciliation policy.

The narrative is "the model does fuzzy recognition; the ledger must be
reproducible and auditable." So every number here is computed in plain Python
with exact decimal math — never by the model. The report is a structured,
auditable artifact: the orchestrator attaches it as the final task artifact.

Checks performed:
1. Field completeness (no null required fields).
2. Line amount: unit_price * qty, and if a stated subtotal exists, compare it.
3. Tax: subtotal * tax_rate -> tax amount, and total = subtotal + tax.
4. Rounding: all money rounded to 2 dp with Decimal ROUND_HALF_UP; any mismatch
   beyond a 0.01 tolerance is flagged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")
TOLERANCE = Decimal("0.01")


def _money(v: Any) -> Decimal | None:
    if v is None:
        return None
    try:
        return Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class ValidationReport:
    ok: bool
    checks: list[Check] = field(default_factory=list)
    computed: dict[str, Any] = field(default_factory=dict)

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append(Check(name=name, ok=ok, detail=detail))

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "computed": self.computed,
            "checks": [
                {"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.checks
            ],
        }


def validate_quote(quote: dict[str, Any], *, stated_subtotal: Any = None,
                   stated_total: Any = None) -> ValidationReport:
    report = ValidationReport(ok=True)

    missing = [k for k, v in quote.items() if v is None]
    report.add(
        "completeness",
        not missing,
        "all required fields present" if not missing else f"missing: {', '.join(missing)}",
    )
    if missing:
        report.ok = False
        return report

    unit_price = _money(quote.get("unit_price"))
    qty = quote.get("qty")
    tax_rate = quote.get("tax_rate")
    report.computed["unit_price"] = str(unit_price)
    report.computed["qty"] = qty
    report.computed["tax_rate"] = str(tax_rate)

    if unit_price is None or qty is None:
        report.add("input_types", False, "unit_price and qty must be numbers")
        report.ok = False
        return report

    # 1) Line amount.
    try:
        qty_d = Decimal(str(qty))
    except (InvalidOperation, ValueError):
        report.add("qty_type", False, f"qty not numeric: {qty!r}")
        report.ok = False
        return report
    line_amount = (unit_price * qty_d).quantize(CENT, rounding=ROUND_HALF_UP)
    report.computed["line_amount"] = str(line_amount)
    report.add("line_amount", True, f"unit_price*qty = {line_amount}")

    if stated_subtotal is not None:
        st = _money(stated_subtotal)
        diff = abs((st or Decimal(0)) - line_amount)
        ok = st is not None and diff <= TOLERANCE
        report.add("subtotal_match", ok,
                   f"stated={st} computed={line_amount} diff={diff}")
        if not ok:
            report.ok = False

    # 2) Tax.
    tax_rate_d: Decimal | None = None
    if tax_rate is not None:
        try:
            tax_rate_d = Decimal(str(tax_rate))
        except (InvalidOperation, ValueError):
            tax_rate_d = None
    if tax_rate_d is None:
        report.add("tax_rate", False, f"tax_rate not numeric: {tax_rate!r}")
        report.ok = False
        return report

    tax_amount = (line_amount * tax_rate_d).quantize(CENT, rounding=ROUND_HALF_UP)
    total = (line_amount + tax_amount).quantize(CENT, rounding=ROUND_HALF_UP)
    report.computed["tax_amount"] = str(tax_amount)
    report.computed["total"] = str(total)
    report.add("tax_amount", True, f"line_amount*tax_rate = {tax_amount}")
    report.add("total", True, f"line_amount+tax = {total}")

    if stated_total is not None:
        tt = _money(stated_total)
        diff = abs((tt or Decimal(0)) - total)
        ok = tt is not None and diff <= TOLERANCE
        report.add("total_match", ok,
                   f"stated={tt} computed={total} diff={diff}")
        if not ok:
            report.ok = False

    # 3) Rounding sanity: qty should be integral for a unit-priced quote.
    qty_integral = qty_d == qty_d.to_integral_value()
    report.add("qty_integral", qty_integral, f"qty={qty_d}")
    if not qty_integral:
        report.ok = False

    return report
