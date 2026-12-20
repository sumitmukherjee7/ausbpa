"""Deterministic provenance check: is every number in an answer backed by a source?

Sources ("the ledger") are the system prompt, the user's text and every tool result. A
number in the answer counts as supported if some ledger value matches it within rounding
(1% relative or 0.05 absolute). Two unit conversions are also accepted, each only where it
makes sense: dividing a value of 1000 or more by 1000 (kWh -> MWh) and multiplying a value
of at most 1 by 100 (a fraction quoted as a percent). Unrestricted rescaling would let
invented numbers through (e.g. "140" would match an R1.4 wall).

Clause identifiers such as "J4D6(1)" or "S37C3" and unit tokens such as "m2" or "CO2" are
not treated as numbers; small whole numbers (0-10) are ignored because they are almost
always counts ("3 storeys", "zone 5").
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

_CLAUSE = re.compile(r"\b(?:Table\s+)?[A-Z]{1,2}\d+[A-Z]\d+[a-z]?(?:\(\d+\))*(?:\([a-z]\))?")
_SPEC = re.compile(r"\bSpec(?:ification)?\.?\s*\d+", re.IGNORECASE)
# a number, optionally preceded by R or U ("R3.7", "U2.0"), but not glued to other letters
_NUMBER = re.compile(
    r"(?:(?<=\bR)|(?<=\bU)|(?<![A-Za-z0-9.,_]))(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
)


def extract_numbers(text: str) -> list[float]:
    text = _SPEC.sub(" ", _CLAUSE.sub(" ", text))
    return [float(m.replace(",", "")) for m in _NUMBER.findall(text)]


def ledger_from(sources: Iterable[Any]) -> set[float]:
    values: set[float] = set()

    def walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, (int, float)):
            values.add(abs(float(node)))
        elif isinstance(node, str):
            values.update(extract_numbers(node))
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)

    for s in sources:
        walk(s)
    return values


def is_supported(value: float, ledger: set[float]) -> bool:
    v = abs(value)
    for base in ledger:
        targets = [base]
        if base >= 1000:
            targets.append(base / 1000)
        if base <= 1:
            targets.append(base * 100)
        if any(abs(v - t) <= max(0.01 * t, 0.051) for t in targets):
            return True
    return False


def unsupported_numbers(answer: str, ledger: set[float],
                        extra: Iterable[float] = ()) -> list[float]:
    found = [*extract_numbers(answer), *extra]
    checked = [v for v in found if not (v == int(v) and 0 <= v <= 10)]
    out: list[float] = []
    for v in checked:
        if not is_supported(v, ledger) and v not in out:
            out.append(v)
    return out


def review_note(unsupported: list[float]) -> str:
    listed = ", ".join(f"{v:g}" for v in unsupported)
    return (
        "Reviewer: these numbers in your final answer do not appear in any tool result or in "
        f"the user's description: {listed}. Do not estimate or derive numbers yourself. Call "
        "final_answer again, quoting only values exactly as the tools reported them (or "
        "leaving the numbers out)."
    )


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
