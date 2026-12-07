"""Единый декларативный реестр интентов (DECISIONS #41).

Specs — **единственный источник** знания об интентах: имя, описание «что
показывает», пример вопроса, обязательные/опциональные параметры, enum-значения,
дефолты и метрики. Консьюмеры (список интентов в промпте, ``INTENT_DESCRIPTIONS``,
экспорт ``docs/intent_schema.json``, сверка Pydantic-моделей, сигнатур функций
и описаний MCP-инструментов) выводятся из реестра или проверяются **против**
него; конфликт — правка всегда в этом модуле, а не в консьюмере.

Ранг specs — **зеркало существующего поведения**: ``allowed_metrics`` не сужает
допустимое сегодня; ограничительная сила реестра — отдельное решение позже
(DECISIONS #41). Few-shot примеры остаются ручными в шаблонах промпта — реестр
их не генерирует. Числовые ограничения (``ge``/``le``) остаются собственностью
Pydantic-моделей и specs не зеркалируются.

Пример вопроса несёт ``golden_case_id`` — id кейса GoldenSet, который его
покрывает: при миграции на семантический слой (TASK-20) реестр сам покажет,
какие кейсы остаются покрытыми.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "INTENT_ORDER",
    "INTENT_SPECS",
    "IntentSpec",
    "ParamSpec",
]


class _Missing:
    """Сентинел «дефолта нет» (в отличие от ``None`` — легитимного дефолта)."""

    def __repr__(self) -> str:  # pragma: no cover - диагностическое
        return "<MISSING>"


MISSING: Final = _Missing()


@dataclass(frozen=True)
class ParamSpec:
    """Спецификация одного параметра интента.

    Attributes
    ----------
    name:
        Имя параметра (ключ JSON-DSL и имя в сигнатуре функции).
    required:
        Обязательность: ``True`` — модель/вызов должны передать явно.
    choices:
        Enum-значения Literal-параметра; ``None`` — параметр свободного типа
        (строка, число, дата, bool).
    default:
        Значение по умолчанию; :data:`MISSING` — дефолта нет (обязательный).
    """

    name: str
    required: bool = False
    choices: tuple[str, ...] | None = None
    default: str | bool | int | float | _Missing | None = MISSING


@dataclass(frozen=True)
class IntentSpec:
    """Спецификация интента: контракт DSL + человекочитаемая семантика.

    Attributes
    ----------
    name:
        Имя интента (ключ JSON-DSL, ключ ``INTENT_REGISTRY``).
    description:
        «Что показывает» — короткое описание для промпта и инструментов.
    example_question:
        Пример вопроса пользователя.
    golden_case_id:
        Id кейса GoldenSet, покрывающего пример.
    mcp_label:
        Короткая подпись в описании возможностей MCP-сервера
        (``mcp_server.SUPPORTED``).
    params:
        Параметры в порядке, определяющем порядок в промпте/схеме.
    default_metric:
        Метрика по умолчанию; ``None`` — у интента нет параметра ``metric``.
    allowed_metrics:
        Допустимые значения ``metric``; пустой кортеж — параметра нет.
    """

    name: str
    description: str
    example_question: str
    golden_case_id: str
    mcp_label: str
    params: tuple[ParamSpec, ...]
    default_metric: str | None = None
    allowed_metrics: tuple[str, ...] = field(default=())

    def param_names(self) -> tuple[str, ...]:
        """Имена параметров в каноническом порядке."""
        return tuple(p.name for p in self.params)


_METRIC: Final[ParamSpec] = ParamSpec(
    name="metric",
    required=False,
    choices=("revenue", "quantity"),
    default="revenue",
)

_SORT_BY: Final[ParamSpec] = ParamSpec(
    name="sort_by",
    required=False,
    choices=("delta", "delta_abs", "period1_value", "period2_value", "name"),
    default="delta_abs",
)


INTENT_SPECS: Final[dict[str, IntentSpec]] = {
    "top_bottom_products": IntentSpec(
        name="top_bottom_products",
        description="лучшие/худшие товары за период (топ или антитоп).",
        example_question="Какие 5 товаров продаются хуже остальных за 2024 год?",
        golden_case_id="test_002_antitop",
        mcp_label="топ/антитоп товаров за период",
        default_metric="revenue",
        allowed_metrics=("revenue", "quantity"),
        params=(
            _METRIC,
            ParamSpec(name="limit", required=False, default=5),
            ParamSpec(name="ascending", required=False, default=False),
            ParamSpec(name="start_date", required=False, default=None),
            ParamSpec(name="end_date", required=False, default=None),
            ParamSpec(name="product_filter", required=False, default=None),
            ParamSpec(name="group_filter", required=False, default=None),
        ),
    ),
    "compare_top_products": IntentSpec(
        name="compare_top_products",
        description=(
            "сравнение топ-товаров двух периодов (L4L): кто вошёл в топ, "
            "кто выпал, кто поднялся или опустился."
        ),
        example_question="Сравни топ-5 товаров за 2023 и 2024 годы",
        golden_case_id="test_031_flagship_compare",
        mcp_label="сравнение топов двух периодов",
        default_metric="revenue",
        allowed_metrics=("revenue", "quantity"),
        params=(
            ParamSpec(name="period1", required=True),
            ParamSpec(name="period2", required=True),
            ParamSpec(name="top_n", required=False, default=5),
            _METRIC,
        ),
    ),
    "negative_revenue": IntentSpec(
        name="negative_revenue",
        description=(
            "отрицательная выручка (возвраты, сторно): сумма, число строк "
            "и количество в разрезе товаров или контрагентов."
        ),
        example_question="Покажи товары с отрицательной выручкой за 2024 год",
        golden_case_id="test_005_negative",
        mcp_label="возвраты/сторно по товарам или контрагентам",
        params=(
            ParamSpec(name="start_date", required=False, default=None),
            ParamSpec(name="end_date", required=False, default=None),
            ParamSpec(
                name="group_by",
                required=False,
                choices=("product", "counterparty"),
                default="product",
            ),
        ),
    ),
    "timeseries": IntentSpec(
        name="timeseries",
        description="динамика продаж по месяцам/кварталам/годам (временной ряд).",
        example_question="Как менялись продажи по месяцам в 2023 году?",
        golden_case_id="test_004_timeseries",
        mcp_label="динамика по дням/месяцам/кварталам/годам",
        default_metric="revenue",
        allowed_metrics=("revenue", "quantity"),
        params=(
            ParamSpec(
                name="freq",
                required=False,
                choices=("D", "W", "M", "Q", "Y", "ME", "MS", "QE", "QS", "YE", "YS", "A"),
                default="M",
            ),
            _METRIC,
            ParamSpec(
                name="agg",
                required=False,
                choices=("sum", "mean", "count"),
                default="sum",
            ),
            ParamSpec(name="start_date", required=False, default=None),
            ParamSpec(name="end_date", required=False, default=None),
            ParamSpec(name="fill_gaps", required=False, default=True),
            ParamSpec(name="product_filter", required=False, default=None),
        ),
    ),
    "counterparty_dynamics": IntentSpec(
        name="counterparty_dynamics",
        description=(
            "сравнение контрагентов в двух периодах: кто вырос/упал "
            "(only_drops оставляет только падения)."
        ),
        example_question="У каких контрагентов упали продажи в 2024 по сравнению с 2023?",
        golden_case_id="test_007_counterparty",
        mcp_label="рост/падение по контрагентам",
        default_metric="revenue",
        allowed_metrics=("revenue", "quantity"),
        params=(
            ParamSpec(name="period1", required=True),
            ParamSpec(name="period2", required=True),
            _METRIC,
            ParamSpec(name="top_n", required=False, default=None),
            ParamSpec(name="min_abs_delta", required=False, default=None),
            _SORT_BY,
            ParamSpec(name="only_drops", required=False, default=False),
            ParamSpec(name="min_base_revenue", required=False, default=None),
        ),
    ),
    "group_dynamics": IntentSpec(
        name="group_dynamics",
        description=(
            "сравнение товарных групп в двух периодах: что просело/выросло "
            "(only_drops оставляет только падения)."
        ),
        example_question="Какие товарные группы просели в 2024 по сравнению с 2023?",
        golden_case_id="test_006_group_dynamics",
        mcp_label="рост/падение по товарным группам",
        default_metric="revenue",
        allowed_metrics=("revenue", "quantity"),
        params=(
            ParamSpec(name="period1", required=True),
            ParamSpec(name="period2", required=True),
            # group_by в модели — свободная строка (без Literal): mirror.
            ParamSpec(name="group_by", required=False, default=None),
            _METRIC,
            ParamSpec(name="top_n", required=False, default=None),
            ParamSpec(name="min_abs_delta", required=False, default=None),
            _SORT_BY,
            ParamSpec(name="only_drops", required=False, default=False),
            ParamSpec(name="group_filter", required=False, default=None),
        ),
    ),
    "total": IntentSpec(
        name="total",
        description="сколько всего продали за период (одна итоговая строка).",
        example_question="Сколько мы продали за 2024 год?",
        golden_case_id="test_003_total",
        mcp_label="итог за период",
        params=(
            ParamSpec(name="start_date", required=False, default=None),
            ParamSpec(name="end_date", required=False, default=None),
            ParamSpec(name="product_filter", required=False, default=None),
        ),
    ),
}

INTENT_ORDER: Final[tuple[str, ...]] = tuple(INTENT_SPECS)
"""Канонический порядок интентов (порядок в промпте, схеме и инструментах)."""
