"""Generate the ignored, canonical GoldSet from its tracked source."""

from __future__ import annotations

import json
import re
import sys
from calendar import monthrange
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.golden.adapter import NonMappable, adapt_expected_dsl, adapt_facts  # noqa: E402
from tests.golden.schema import GENERIC_ITEMS, canonical_params  # noqa: E402

SOURCE = ROOT / "tests" / "golden" / "GoldenSet.py"
FIXTURE = ROOT / "tests" / "fixtures" / "golden_sales.csv"
OUTPUT = ROOT / "tests" / "golden" / "cases.json"

REFUSE_IDS = {
    "test_008_memory_pronoun",
    "test_016_context_change_intent",
    "test_023_l4l_specific",
    "test_029_context_pronoun_products",
    "test_033_vat",
}
CLARIFY_MISSING = {"test_009_memory_ellipsis": "period2"}
NOTES = {
    "test_008_memory_pronoun": "products у compare_top_products вне MVP (D4) → refuse",
    "test_009_memory_ellipsis": (
        "period2 обязателен (D3); из истории восстанавливается только period1"
    ),
    "test_016_context_change_intent": (
        "Refuse важнее clarify (DECISIONS.md): product_filter у counterparty_dynamics "
        "не поддерживается → refuse сразу, без уточнения периода."
    ),
    "test_023_l4l_specific": "products у compare_top_products вне MVP (D4) → refuse",
    "test_029_context_pronoun_products": (
        "несколько product_filter вне MVP (D4) → refuse"
    ),
    "test_033_vat": "revenue_vat вне MVP (D4); честный refuse вместо xfail",
    "test_036_default_limit": (
        "limit:5 — канон S1 (DECISIONS.md#1); эталон и производная согласованы"
    ),
}
REFUSAL_REASONS = {
    "test_008_memory_pronoun": ["не поддерживается", "сравнен"],
    "test_016_context_change_intent": ["не поддерживается", "контрагент"],
    "test_023_l4l_specific": ["не поддерживается", "сравнен"],
    "test_029_context_pronoun_products": ["не поддерживается", "товар"],
    "test_033_vat": ["не поддерживается", "НДС"],
}
NUMERIC_FACT_CASES = {
    "test_003_total",
    "test_004_timeseries",
    "test_005_negative",
    "test_017_context_relative_dates",
    "test_018_negative_counterparty",
    "test_025_total_year",
    "test_027_negative_specific_month",
    "test_032_quantity",
    "test_035_granularity_day",
    "test_037_negative_context",
    "test_040_week_granularity",
    "test_049_total_quarter",
}
GOLDEN_JSON_RE = re.compile(r'GOLDEN_SET_JSON\s*=\s*"""(.*?)"""', re.DOTALL)


def _read_source() -> list[dict[str, Any]]:
    text = SOURCE.read_text(encoding="utf-8")
    match = GOLDEN_JSON_RE.search(text)
    if match is None:
        raise ValueError(f"{SOURCE.relative_to(ROOT)} has no GOLDEN_SET_JSON")
    cases = json.loads(match.group(1))
    if not isinstance(cases, list):
        raise ValueError("GOLDEN_SET_JSON must contain a list")
    return cases


def _date_range(period: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    if match := re.fullmatch(r"(\d{4})-Q([1-4])", period):
        year, quarter = int(match.group(1)), int(match.group(2))
        month = (quarter - 1) * 3 + 1
        last_month = month + 2
        return (
            pd.Timestamp(year, month, 1),
            pd.Timestamp(year, last_month, monthrange(year, last_month)[1]),
        )
    if match := re.fullmatch(r"(\d{4})-(\d{2})", period):
        year, month = int(match.group(1)), int(match.group(2))
        return (
            pd.Timestamp(year, month, 1),
            pd.Timestamp(year, month, monthrange(year, month)[1]),
        )
    if match := re.fullmatch(r"\d{4}", period):
        year = int(period)
        return pd.Timestamp(year, 1, 1), pd.Timestamp(year, 12, 31)
    if match := re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
        day = pd.Timestamp(period)
        return day, day
    raise ValueError(f"Unsupported numeric-fact period: {period!r}")


def _filter_values(frame: pd.DataFrame, column: str, values: Any) -> pd.DataFrame:
    if isinstance(values, str):
        values = [values]
    return frame[frame[column].isin(values)]


def _fact_value(
    frame: pd.DataFrame,
    fact: dict[str, Any],
    dsl: dict[str, Any],
) -> int | float:
    start, end = _date_range(str(fact["period"]))
    selected = frame[frame["date"].between(start, end)]
    params = dsl.get("params", {})
    if params.get("product_filter"):
        selected = _filter_values(selected, "product", params["product_filter"])
    if params.get("group_filter"):
        selected = _filter_values(selected, "product_group", params["group_filter"])

    item = str(fact["item"])
    if item.lower() not in GENERIC_ITEMS:
        for column in ("product", "product_group", "counterparty"):
            matches = selected[column].astype(str) == item
            if matches.any():
                selected = selected[matches]
                break
        else:
            raise ValueError(f"GoldSet fact item is absent from fixture: {fact['item']!r}")

    metric = str(fact["metric"])
    if metric not in {"revenue", "quantity"}:
        raise ValueError(f"Unsupported numeric-fact metric: {metric!r}")
    if dsl.get("intent") == "negative_revenue":
        selected = selected[selected["revenue"] < 0]

    total = selected[metric].sum()
    return int(total) if metric == "quantity" else float(total)


def _transform_case(
    raw: dict[str, Any], frame: pd.DataFrame
) -> dict[str, Any]:
    case_id = str(raw["id"])
    case: dict[str, Any] = {
        key: raw[key]
        for key in ("id", "category", "question", "mock_today")
        if key in raw
    }

    result_entities = raw.get("result_entities")
    history = raw.get("history_dsl")
    if history is not None:
        history = dict(history)
        history_entities = history.pop("result_entities", None)
        if history_entities is None and isinstance(history.get("params"), dict):
            history_params = dict(history["params"])
            history_entities = history_params.pop("result_entities", None)
            history["params"] = history_params
        if result_entities is None:
            result_entities = history_entities
        elif history_entities is not None and history_entities != result_entities:
            raise ValueError(f"{case_id}: conflicting result_entities")
        case["history_dsl"] = adapt_expected_dsl({"expected_dsl": history})
        if case["history_dsl"] is None:
            raise ValueError(f"{case_id}: history DSL cannot be mapped")
        canonical_params(case["history_dsl"])
    else:
        case["history_dsl"] = None
    if result_entities is not None:
        case["result_entities"] = result_entities

    dsl: dict[str, Any] | None = None
    if raw.get("expected_dsl") is not None:
        try:
            dsl = adapt_expected_dsl(raw)
        except NonMappable:
            dsl = None

    if case_id in REFUSE_IDS:
        status = "refuse"
        dsl = None
    elif case_id in CLARIFY_MISSING:
        status = "clarify"
        dsl = None
    elif dsl is not None:
        status = "ok"
        canonical_params(dsl)
    else:
        source_facts = adapt_facts(raw.get("expected_facts"))
        status = "clarify" if source_facts[0]["type"] == "clarify" else "refuse"

    if case_id == "test_036_default_limit" and dsl is not None:
        dsl["params"].pop("ascending", None)

    facts = adapt_facts(raw.get("expected_facts"))
    if case_id in CLARIFY_MISSING:
        facts = [{"type": "clarify", "missing": CLARIFY_MISSING[case_id]}]
    elif case_id in REFUSE_IDS:
        facts = [
            {"type": "refusal", "reason_contains": REFUSAL_REASONS[case_id]}
        ]

    if case_id in NUMERIC_FACT_CASES:
        if status != "ok" or dsl is None:
            raise ValueError(f"{case_id}: numeric fact case has no executable DSL")
        value_facts = [fact for fact in facts if fact["type"] == "value"]
        if len(value_facts) != 1:
            raise ValueError(f"{case_id}: expected exactly one numeric value fact")
        value_facts[0]["value"] = _fact_value(frame, value_facts[0], dsl)

    case.update(
        expected_status=status,
        expected_intent=dsl["intent"] if status == "ok" and dsl else "UNKNOWN",
        expected_dsl=dsl if status == "ok" else None,
        expected_facts=facts,
    )
    if case_id in NOTES:
        case["notes"] = NOTES[case_id]
    return case


def main() -> None:
    if not FIXTURE.is_file():
        raise FileNotFoundError(f"Missing synthetic GoldSet fixture: {FIXTURE}")
    frame = pd.read_csv(FIXTURE, parse_dates=["date"])
    cases = [_transform_case(raw, frame) for raw in _read_source()]
    if len(cases) != 50 or sum(
        "value" in fact for case in cases for fact in case["expected_facts"]
    ) != 12:
        raise ValueError("Generated GoldSet must contain 50 cases and 12 numeric facts")

    document = {"version": "6.4", "cases": cases}
    OUTPUT.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Generated {OUTPUT.relative_to(ROOT)} ({len(cases)} cases, 12 numeric facts)")


if __name__ == "__main__":
    main()
