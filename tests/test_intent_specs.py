"""Тесты единого реестра интентов и асимметричной сверки (DECISIONS #41).

Ключевые инварианты:

* specs — единственный источник: константы ``llm_agent`` выводятся из реестра;
* сверка асимметричная: analytics/сигнатуры/Pydantic проверяются **против**
  specs, конфликт называет отставшую сторону;
* системный промпт байт-в-байт стабилен (golden-hash) — реестр меняет только
  источник данных, не текст;
* экспорт ``docs/intent_schema.json`` детерминирован.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date

import pytest

from onec_analyst import llm_agent
from onec_analyst.intent_specs import INTENT_SPECS

# Golden-hash системного промпта на момент введения реестра (коммит 5fb0a34):
# build_system_prompt(today=date(2026, 12, 7)), data_profile=None.
# Любой байт разницы — промпт изменился; KV-кэш и few-shot это почувствуют.
PROMPT_SNAPSHOT_SHA256 = "2711d65b6219ff881a0673644ba39b0a25db5a06541ff5541c82a8a9003b375d"


# --------------------------------------------------------------------------- #
# Specs как единственный источник
# --------------------------------------------------------------------------- #
def test_llm_constants_derived_from_specs() -> None:
    """Константы llm_agent не дублируют реестр, а выводятся из него."""
    assert llm_agent.INTENT_NAMES == tuple(INTENT_SPECS)
    assert llm_agent.INTENT_PARAMETER_NAMES == {
        name: spec.param_names() for name, spec in INTENT_SPECS.items()
    }
    assert llm_agent.INTENT_DESCRIPTIONS == {
        name: spec.description for name, spec in INTENT_SPECS.items()
    }
    assert llm_agent.INTENT_EXAMPLES == {
        name: spec.example_question for name, spec in INTENT_SPECS.items()
    }


def test_specs_mirror_existing_contract() -> None:
    """Specs — зеркало существующего поведения, а не новая версия контракта."""
    # У total и negative_revenue параметра metric нет и никогда не было.
    assert INTENT_SPECS["total"].allowed_metrics == ()
    assert INTENT_SPECS["negative_revenue"].allowed_metrics == ()
    # Дефолт метрики везде revenue («умные метрики» v1: деньги по умолчанию).
    for name, spec in INTENT_SPECS.items():
        if spec.allowed_metrics:
            assert spec.default_metric == "revenue", name
            assert "revenue" in spec.allowed_metrics, name
    # Регистр ключей реестра совпадает с dispatch-реестром analytics.
    from onec_analyst.analytics import INTENT_REGISTRY

    assert set(INTENT_SPECS) == set(INTENT_REGISTRY)


def test_examples_covered_by_golden_cases() -> None:
    """Каждый пример вопроса несёт id кейса GoldenSet с тем же интентом."""
    import json
    import re
    from pathlib import Path

    source = Path("tests/golden/GoldenSet.py").read_text(encoding="utf-8")
    match = re.search(r'GOLDEN_SET_JSON\s*=\s*"""(.*?)"""', source, re.S)
    assert match is not None, "в эталоне не найден GOLDEN_SET_JSON"
    cases = {case["id"]: case for case in json.loads(match.group(1))}
    assert len(cases) >= 55, "GoldenSet не распознан"
    for spec in INTENT_SPECS.values():
        case = cases.get(spec.golden_case_id)
        assert case is not None, f"{spec.name}: кейс {spec.golden_case_id} не найден"
        assert case["expected_intent"] == spec.name, (
            f"{spec.name}: golden_case_id указывает на интент {case['expected_intent']}"
        )


# --------------------------------------------------------------------------- #
# Асимметричная сверка
# --------------------------------------------------------------------------- #
def test_check_schema_sync_passes() -> None:
    """Полная сверка проходит на актуальном коде (specs консистентны)."""
    llm_agent.check_schema_sync()


def test_check_schema_sync_points_to_analytics(monkeypatch: pytest.MonkeyPatch) -> None:
    """Расхождение в analytics называется со стороны analytics, правка — в specs."""
    from onec_analyst import analytics

    drifted = dict(analytics.INTENT_PARAMETERS)
    drifted["total"] = ("start_date", "end_date")  # потеряли product_filter
    monkeypatch.setattr(analytics, "INTENT_PARAMETERS", drifted)
    with pytest.raises(RuntimeError, match="analytics"):
        llm_agent.check_schema_sync()


def test_check_schema_sync_points_to_function_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Лишний параметр в specs падает со стороны сигнатуры функции."""
    from onec_analyst.intent_specs import IntentSpec, ParamSpec

    drifted = dict(INTENT_SPECS)
    drifted["total"] = IntentSpec(
        **{
            **drifted["total"].__dict__,
            "params": (*drifted["total"].params, ParamSpec(name="bogus")),
        }
    )
    monkeypatch.setattr(llm_agent, "INTENT_SPECS", drifted)
    with pytest.raises(RuntimeError, match="функция total"):
        llm_agent.check_schema_sync()


def test_check_schema_sync_points_to_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Обязательность параметра сверяется: опциональный в specs, обязательный в модели."""
    from onec_analyst.intent_specs import IntentSpec, ParamSpec

    drifted = dict(INTENT_SPECS)
    drifted["compare_top_products"] = IntentSpec(
        **{
            **drifted["compare_top_products"].__dict__,
            "params": (
                ParamSpec(name="period1", required=False),  # в модели обязателен
                ParamSpec(name="period2", required=True),
                ParamSpec(name="top_n", required=False, default=5),
                ParamSpec(name="metric", required=False, default="revenue"),
            ),
        }
    )
    monkeypatch.setattr(llm_agent, "INTENT_SPECS", drifted)
    with pytest.raises(RuntimeError, match="модель compare_top_products"):
        llm_agent.check_schema_sync()


# --------------------------------------------------------------------------- #
# Snapshot промпта и детерминированный экспорт
# --------------------------------------------------------------------------- #
def test_system_prompt_snapshot_unchanged() -> None:
    """Промпт байт-в-байт совпадает с зафиксированным состоянием."""
    prompt = llm_agent.build_system_prompt(today=date(2026, 12, 7))
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert digest == PROMPT_SNAPSHOT_SHA256, (
        "Системный промпт изменился: список интентов/параметров в промпте "
        "собирается из intent_specs — проверь, что менялся только источник, "
        "а не текст (DECISIONS #41). Если изменение осознанное — обнови hash "
        "и KV-кэш-соображения в CHANGELOG."
    )


def test_export_schema_deterministic(tmp_path) -> None:
    """Экспорт стабилен: два запуска дают идентичные байты, ключи не прыгают."""
    first_path = tmp_path / "schema_first.json"
    second_path = tmp_path / "schema_second.json"
    first = llm_agent.export_schema(str(first_path))
    second = llm_agent.export_schema(str(second_path))
    assert first == second
    assert first_path.read_bytes() == second_path.read_bytes()
    # Каждая карточка интента несёт связь с GoldenSet и метрики.
    for name, card in first["intents"].items():
        assert card["golden_case_id"], name
        assert set(card["metrics"]["allowed"]) == set(INTENT_SPECS[name].allowed_metrics)


def test_export_schema_matches_committed_file(tmp_path) -> None:
    """Файл docs/intent_schema.json в репо — ровно то, что выводит реестр."""
    from onec_analyst.paths import find_repo_root

    committed = find_repo_root() / "docs" / "intent_schema.json"
    fresh_path = tmp_path / "schema_fresh.json"
    llm_agent.export_schema(str(fresh_path))
    assert json.loads(committed.read_text(encoding="utf-8")) == json.loads(
        fresh_path.read_text(encoding="utf-8")
    )


# --------------------------------------------------------------------------- #
# MCP-описания против specs
# --------------------------------------------------------------------------- #
def test_mcp_descriptions_match_specs() -> None:
    """SUPPORTED: состав интентов и подписи соответствуют реестру."""
    from onec_analyst.mcp_server import check_specs_sync

    check_specs_sync()  # RuntimeError при расхождении
