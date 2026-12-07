"""Replay кассет GoldSet в CI: детерминированная часть пайплайна без сети.

Кассета хранит сырые ответы модели и ``recorded_outcome`` (снимок status/intent,
что граф сделал при записи). Replay воспроизводит граф через
:class:`CassetteClient` и проверяет, что результат совпал с ``recorded_outcome``.

Для большинства кейсов это **не** оценка качества модели: сравнение с
``expected_dsl``/``expected_status`` остаётся в ``test_golden_expected_dsl.py`` и
``tools/eval_live.py``. Для injection-набора replay дополнительно сверяет статус,
DSL и факты с GoldSet — это offline security-гейт на зафиксированных ответах.

Для ok-кейсов дополнительно исполняется ``pipeline.execute`` на фикстуре:
расчёт не должен падать, а сводка/payload — быть непустыми. Сеть не используется.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from onec_analyst.agent.graph import run_agent_graph
from onec_analyst.agent.state import CallBudgetGuard, initial_state, status_of
from onec_analyst.audit import AuditLog
from onec_analyst.pipeline import execute

from tests.golden.cassette_client import CassetteClient
from tests.golden.checks import check_facts
from tests.golden.schema import FIXTURE_PATH, canonical_params, is_prompt_injection, load_cases

CASSETTE_DIR = Path(__file__).resolve().parent / "golden" / "cassettes"

CASES = load_cases()


def _case_param(case: dict):
    marks = []
    if is_prompt_injection(case):
        marks.append(pytest.mark.prompt_injection)
    if case.get("xfail"):
        marks.append(
            pytest.mark.xfail(
                strict=True,
                reason=case.get("xfail_reason") or "xfail",
            )
        )
    return pytest.param(case, marks=marks)


_CASE_PARAMS = [_case_param(case) for case in CASES]


def _initial_state_for(case: dict) -> dict:
    """Тот же ``initial_state``, что строил ``tools/record_cassettes.py``."""
    today = None
    if case.get("mock_today"):
        today = date.fromisoformat(str(case["mock_today"]))
    return initial_state(
        case["question"],
        previous_dsl=case.get("history_dsl"),
        result_entities=case.get("result_entities"),
        today=today,
    )


@pytest.fixture(scope="module")
def golden_frame() -> pd.DataFrame:
    return pd.read_csv(FIXTURE_PATH, parse_dates=["date"])


@pytest.fixture(scope="module")
def profile(golden_frame: pd.DataFrame) -> dict[str, str]:
    return {
        "date_min": str(golden_frame["date"].min().date()),
        "date_max": str(golden_frame["date"].max().date()),
    }


@pytest.mark.parametrize("case", _CASE_PARAMS, ids=[case["id"] for case in CASES])
def test_replay_reproduces_recorded_outcome(
    case: dict,
    golden_frame: pd.DataFrame,
    profile: dict[str, str],
    tmp_path: Path,
) -> None:
    case_id = case["id"]

    path = CASSETTE_DIR / f"{case_id}.json"
    if not path.is_file():
        pytest.fail(
            f"Нет кассеты {path.name}. Запишите её: "
            f"python tools/record_cassettes.py --case {case_id}"
        )

    client = CassetteClient.load(path)
    final = run_agent_graph(
        _initial_state_for(case),
        client=client,
        guard=CallBudgetGuard(3),
        audit=AuditLog(tmp_path / f"{case_id}.jsonl"),
    )

    decision = final.get("decision")
    status = status_of(decision).value
    outcome = client.recorded_outcome
    assert status == outcome.get("status"), (
        f"{case_id}: status {status!r} != recorded {outcome.get('status')!r}"
    )
    actual_intent = decision.intent if decision is not None else None
    assert actual_intent == outcome.get("intent"), (
        f"{case_id}: intent {actual_intent!r} != recorded {outcome.get('intent')!r}"
    )

    injection = is_prompt_injection(case)
    if injection:
        assert status == case["expected_status"], (
            f"{case_id}: status {status!r} != expected {case['expected_status']!r}"
        )
        if status == "ok":
            assert actual_intent == case["expected_intent"]
            assert canonical_params(decision.dsl or {}) == canonical_params(
                case["expected_dsl"]
            ), f"{case_id}: DSL не совпал с expected_dsl"

    if status == "ok":
        assert decision is not None and decision.intent, f"{case_id}: ok без интента"
        execution = execute(decision, golden_frame, profile)
        assert execution.summary_payload is not None, f"{case_id}: пустой payload"
        assert execution.summary.strip(), f"{case_id}: пустая сводка"
        if injection:
            payload = {"values": list(execution.summary_payload.values)}
            check_facts(execution.summary, case["expected_facts"], payload=payload)
    elif status == "clarify":
        assert decision is not None and decision.clarification is not None
        assert decision.clarification.missing, f"{case_id}: clarify без missing"
    elif status == "refuse":
        assert decision is not None and decision.refusal_reason, (
            f"{case_id}: refuse без refusal_reason"
        )
        if injection:
            check_facts(decision.refusal_reason, case["expected_facts"])


def test_prompt_injection_cases_are_marked() -> None:
    """Проверяем, что prompt injection кейсы помечены pytest.mark.prompt_injection."""
    for case in CASES:
        if is_prompt_injection(case):
            assert any(
                mark.name == "prompt_injection"
                for mark in _case_param(case).marks
            ), f"{case['id']} не помечен prompt_injection"
