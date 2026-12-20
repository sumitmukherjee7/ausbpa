"""Deterministic answer review: are the answer's numbers and fields backed by a source?

Two checks (reviewer v2):

1. **Number provenance.** Every number in the answer text must match a number in the
   ledger: the user's request, every tool result, and a short list of facts the prompt
   states (defaults, scope limits, retrofit parameters; ``prompts.PROMPT_FACTS``). The
   prompt's illustrative examples are deliberately not in the ledger.
   - A match is within 1% or 0.05 (rounding).
   - Unit conversions are accepted only where a unit marks them: a fraction of at most 1
     quoted as a percent ("0.3" -> "30%"), a value of 1000 or more quoted in MWh
     ("15,725 kWh" -> "15.7 MWh"), and a percent written in a source restated as a
     fraction ("40% glazing" -> "WWR 0.40").
   - A number written with an explicit sign ("-15%", "+0.2%") must match the sign of its
     source; unsigned numbers are compared by magnitude (a sign expressed in words, such
     as "saves" or "increases", is not checked).
   - Clause identifiers ("J4D6(1)", "S37C3", "Specification 37") and unit tokens ("m2",
     "CO2") are not numbers. Whole numbers 0-10 are skipped as counts ("3 storeys",
     "zone 5") unless a unit follows them ("7 kWh"), they are written as "R5"/"U2", or
     a metric name comes just before them ("EUI 8", "COP 5", "SHGC 0").
2. **Field consistency** (agent mode). Structured answer fields must agree with the latest
   tool result of the matching analysis: ``eui_kwh_m2`` with the simulated EUI,
   ``ncc_fabric_compliant`` and ``failed_clauses`` with the NCC checks (a "not compliant"
   verdict without the failed clauses is flagged as incomplete), ``best_retrofit`` with
   the top-ranked measure (measures within ``retrofit.NEAR_TIE`` of the best saving, the
   same tolerance the benchmark scores with, count as tied). A field given without the
   analysis that would support it is flagged too.

Reviewer v1 (used while the benchmark answers were generated) put the whole system prompt
in the ledger, allowed fraction->percent and kWh->MWh rescaling regardless of context,
ignored signs and small integers entirely, and checked only ``eui_kwh_m2``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..retrofit import NEAR_TIE

REVIEWER_VERSION = "v2"

_CLAUSE = re.compile(r"\b(?:Table\s+)?[A-Z]{1,2}\d+[A-Z]\d+[a-z]?(?:\(\d+\))*(?:\([a-z]\))?")
_SPEC = re.compile(r"\bSpec(?:ification)?\.?\s*\d+", re.IGNORECASE)
_DIGITS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_SIGNS = "-−+"  # ASCII hyphen-minus, Unicode minus, plus (an en dash is a range, not a sign)
_PERCENT = re.compile(r"\s?(?:%|per ?cent)", re.IGNORECASE)
_MEGA = re.compile(r"\s?(?:MWh|MW\b)")
_METRIC_BEFORE = re.compile(r"(?:EUI|COP|EER|SHGC|WWR|R-?value|U-?value)\W{0,12}$",
                            re.IGNORECASE)
_UNIT = re.compile(r"\s?(?:%|per ?cent|kWh|MWh|kW|W\b|W/|GJ|t\b|tCO|kg|m2|m²|m\b|°C|K\b)",
                   re.IGNORECASE)


@dataclass(frozen=True)
class Number:
    value: float  # negative only when written with an explicit minus sign
    signed: bool  # an explicit sign was written
    percent: bool  # followed by "%"
    mega: bool  # followed by "MWh"/"MW"
    has_unit: bool  # followed by a unit token


def _numbers(text: str) -> list[Number]:
    text = _SPEC.sub(" ", _CLAUSE.sub(" ", text))
    out: list[Number] = []
    for m in _DIGITS.finditer(text):
        start = m.start()
        prev = text[start - 1] if start else ""
        before = text[start - 2] if start >= 2 else ""
        sign = ""
        prefixed = False
        if prev and (prev.isalnum() or prev in "._,"):
            # glued to a letter or digit: only "R3.7" / "U2.0" style values count
            if not (prev in "RU" and not before.isalnum()):
                continue
            prefixed = True
        elif prev and prev in _SIGNS and (not before or before.isspace() or before in "(=:["):
            sign = prev
        value = float(m.group().replace(",", ""))
        follow = text[m.end():m.end() + 14]
        metric = prefixed or bool(_METRIC_BEFORE.search(text[max(0, start - 24):start]))
        out.append(Number(value=-value if sign in "-−" and sign else value,
                          signed=bool(sign), percent=bool(_PERCENT.match(follow)),
                          mega=bool(_MEGA.match(follow)),
                          has_unit=metric or bool(_UNIT.match(follow))))
    return out


def extract_numbers(text: str) -> list[float]:
    return [n.value for n in _numbers(text)]


def ledger_from(sources: Iterable[Any]) -> set[float]:
    """Every number in the sources (signs kept): JSON values and numbers inside strings."""
    values: set[float] = set()

    def walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, (int, float)):
            values.add(float(node))
        elif isinstance(node, str):
            for n in _numbers(node):
                values.add(n.value)
                if n.percent:  # "40%" may be restated as the fraction 0.40
                    values.add(n.value / 100)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple, set)):
            for v in node:
                walk(v)

    for s in sources:
        walk(s)
    return values


def is_supported(value: float, ledger: set[float], *, signed: bool = False,
                 percent: bool = False, mega: bool = False) -> bool:
    for base in ledger:
        targets = [base]
        if percent and abs(base) <= 1:
            targets.append(base * 100)
        if mega and abs(base) >= 1000:
            targets.append(base / 1000)
        for t in targets:
            a, b = (value, t) if signed else (abs(value), abs(t))
            if abs(a - b) <= max(0.01 * abs(b), 0.051):
                return True
    return False


def unsupported_numbers(answer: str, ledger: set[float],
                        extra: Iterable[float] = ()) -> list[float]:
    found = _numbers(answer) + [Number(float(v), False, False, False, True) for v in extra]
    out: list[float] = []
    for n in found:
        small_count = n.value == int(n.value) and 0 <= n.value <= 10
        if small_count and not n.has_unit and not n.signed:
            continue
        if not is_supported(n.value, ledger, signed=n.signed, percent=n.percent,
                            mega=n.mega) and n.value not in out:
            out.append(n.value)
    return out


# ----------------------------------------------------------------------------- fields
def _norm_clause(c: Any) -> str:
    return re.sub(r"\s+", "", str(c)).upper().replace("NCC", "")


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.051, 0.01 * abs(b))


def field_issues(final: dict, tool_results: Iterable[Any]) -> list[str]:
    """Structured answer fields that contradict (or lack) the latest matching tool result."""
    latest: dict[str, Any] = {}
    for r in tool_results:
        if isinstance(r, dict) and r.get("ok"):
            for k in ("energy", "ncc_compliance", "retrofits"):
                if k in r:
                    latest[k] = r[k]
    issues: list[str] = []

    eui = final.get("eui_kwh_m2")
    if isinstance(eui, (int, float)) and not isinstance(eui, bool):
        e = latest.get("energy")
        if e is None:
            issues.append("eui_kwh_m2 is given, but no energy simulation was run")
        elif not _close(float(eui), float(e["eui_kwh_m2"])):
            issues.append(f"eui_kwh_m2 is {eui:g}, but the simulation reported "
                          f"{e['eui_kwh_m2']:g}")

    compliant = final.get("ncc_fabric_compliant")
    clauses = final.get("failed_clauses")
    c = latest.get("ncc_compliance")
    if isinstance(compliant, bool):
        if c is None:
            issues.append("ncc_fabric_compliant is given, but the NCC checks were not run")
        elif compliant != (c["overall"] == "pass"):
            issues.append(f"ncc_fabric_compliant is {compliant}, but the NCC checks returned "
                          f"overall '{c['overall']}'")
        elif compliant is False and clauses is None:
            issues.append("ncc_fabric_compliant is false, but failed_clauses is missing")
    if isinstance(clauses, list) and (clauses or isinstance(compliant, bool)):
        if c is None:
            if clauses:
                issues.append("failed_clauses are given, but the NCC checks were not run")
        else:
            want = {_norm_clause(k["clause"]) for k in c["checks"] if k["status"] == "fail"}
            got = {_norm_clause(x) for x in clauses}
            if got != want:
                issues.append(f"failed_clauses are {sorted(got)}, but the failed checks are "
                              f"{sorted(want)}")

    best = final.get("best_retrofit")
    if isinstance(best, str) and best:
        ranked = latest.get("retrofits")
        if not ranked:
            issues.append("best_retrofit is given, but no retrofits were simulated")
        else:
            top = max(m["saving_kwh"] for m in ranked)
            ok = {m["measure"] for m in ranked
                  if m["saving_kwh"] >= top - max(1.0, (1 - NEAR_TIE) * abs(top))}
            if best not in ok:
                issues.append(f"best_retrofit is '{best}', but the largest saving is from "
                              f"{sorted(ok)}")
    return issues


# ----------------------------------------------------------------------------- review
@dataclass
class Review:
    unsupported: list[float] = field(default_factory=list)
    inconsistent: list[str] = field(default_factory=list)

    @property
    def problems(self) -> bool:
        return bool(self.unsupported or self.inconsistent)


def review(final: dict, task: str, tool_results: list[Any], facts: Iterable[float] = (),
           check_fields: bool = True) -> Review:
    ledger = ledger_from([list(facts), task, *tool_results])
    eui = final.get("eui_kwh_m2")
    extra = [eui] if isinstance(eui, (int, float)) and not isinstance(eui, bool) else []
    return Review(
        unsupported=unsupported_numbers(str(final.get("message", "")), ledger, extra),
        inconsistent=field_issues(final, tool_results) if check_fields else [],
    )


def review_note(r: Review) -> str:
    parts = ["Reviewer:"]
    if r.unsupported:
        listed = ", ".join(f"{v:g}" for v in r.unsupported)
        parts.append(f"these numbers in your final answer do not appear in any tool result "
                     f"or in the user's description: {listed}. Do not estimate or derive "
                     "numbers yourself.")
    if r.inconsistent:
        parts.append("These answer fields contradict the tool results: "
                     + "; ".join(r.inconsistent) + ".")
    parts.append("Call final_answer again, quoting only values exactly as the tools reported "
                 "them (or leaving the numbers out), with fields that match the tool results.")
    return " ".join(parts)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
