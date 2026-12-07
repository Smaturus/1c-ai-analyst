"""Диспетчер запроса: вопрос → план → защита → расчёт → сводка.

Единая точка входа для Streamlit и LangGraph. Модуль не импортирует
Streamlit: UI получает :class:`AssistantResult` и сам решает, что рисовать.
Офлайн-путь (``use_llm=False``) не меняется с этапа 1; агентный путь
(``use_llm=True``) идёт через :func:`onec_analyst.agent.graph.run_agent_graph`
и возвращает те же ``clarify``/``refuse``/``error``/``fallback`` статусы
(см. ADR 0013, этап 2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import pandas as pd

from onec_analyst.agent.state import MAX_CLARIFICATIONS
from onec_analyst.analytics import PRODUCT, PRODUCT_GROUP
from onec_analyst.clarification import CLARIFICATION_LIMIT_ERROR, force_interpretation
from onec_analyst.input_guard import NEUTRAL_REFUSAL, inspect_user_input
from onec_analyst.llm_agent import (
    AgentDecision,
    ClarificationPlan,
    LLMPlanner,
    LLMSettings,
    RuleBasedPlanner,
    guard_decision,
    guard_metric,
    settings_from_env,
)
from onec_analyst.pipeline import ExecutionResult, execute, extract_entities
from onec_analyst.session import ConversationState
from onec_analyst.summary import SummaryPayload


class DispatchError(ValueError):
    """Ошибка ``dispatch_intent`` с сохранённым решением для UI.

    UI показывает то же сообщение, что и раньше (``Детали: …``), но получает и
    DSL/интент, чтобы отрисовать «Технические детали». Ошибка не глотается;
    класс совместим с ``ValueError``, который исторически ловил ``app.py``.
    """

    def __init__(self, decision: AgentDecision, original: BaseException) -> None:
        super().__init__(str(original))
        self.decision = decision
        self.original = original


@dataclass(frozen=True)
class AssistantResult:
    """Результат обработки вопроса для UI.

    Attributes
    ----------
    ok:
        Удалось ли получить исполнимый DSL (как ``AgentDecision.ok``).
    intent:
        Имя интента или ``clarification``.
    params:
        Параметры DSL.
    dsl:
        JSON-безопасный DSL для «Технических деталей».
    clarification:
        Уточняющий вопрос планировщика, если он был.
    error:
        Дружелюбное описание ошибки планирования.
    result:
        DataFrame результата; ``None`` для уточнения/ошибки.
    summary:
        Готовая текстовая сводка (``payload.text``).
    payload:
        Структурированная сводка для eval/факт-чека.
    trace:
        Шаги текущего запроса (``plan``, ``guard``, ``dispatch``, ``summary``).
    source:
        ``"llm"`` или ``"rules"`` — чем получен DSL после защиты.
    raw_response:
        Сырой ответ модели (для блока «Технические детали»).
    llm_request:
        Текст, отправленный модели в последнем вызове (system + user) — для
        диагностики, когда ответа не было.
    llm_success:
        Был ли успешный вызов LLM **до** ``guard_decision``: лимит считается
        по факту вызова, даже если защита заменила решение правилами.
    status:
        Явный статус агентного решения: ``ok`` | ``clarify`` | ``refuse`` |
        ``error`` | ``fallback`` (ADR 0013). Аддитивное поле: офлайн-путь
        отдаёт ``ok``/``clarify`` как раньше.
    refusal_reason:
        Причина отказа для ``status="refuse"``; для остальных статусов — ``None``.
    executed_params:
        Параметры, с которыми решение реально исполнено: после резолюции
        ``product_filter``/``group_filter`` по каталогу витрины
        (:func:`onec_analyst.pipeline.execute`). Нужны только для диагностики
        в «Технических деталях»: ``params``/``dsl`` остаются тем, что вернула
        модель.
    degraded:
        Ответ на правилах после лимита уточнений при ``status="ok"`` (ADR 0007).
    clarification_limit_applied:
        Сработал путь лимита уточнений (успех или честный отказ уровня 3).
    """

    ok: bool
    intent: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    dsl: dict[str, Any] = field(default_factory=dict)
    clarification: ClarificationPlan | None = None
    error: str | None = None
    result: pd.DataFrame | None = None
    summary: str = ""
    payload: SummaryPayload | None = None
    trace: tuple[str, ...] = ()
    source: str = "rules"
    raw_response: str = ""
    llm_request: str = ""
    llm_success: bool = False
    status: str = "ok"
    refusal_reason: str | None = None
    executed_params: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    clarification_limit_applied: bool = False

    def as_decision(self) -> AgentDecision:
        """Восстановить :class:`AgentDecision` для отрисовки результата."""
        return AgentDecision(
            ok=self.ok,
            intent=self.intent,
            params=dict(self.params),
            clarification=self.clarification,
            error=self.error,
            raw_response=self.raw_response,
            llm_request=self.llm_request,
            dsl=dict(self.dsl),
            source=self.source,
            status=self.status,
            refusal_reason=self.refusal_reason,
            degraded=self.degraded,
        )


def _offline_clarification_limit_decision(
    question: str,
    decision: AgentDecision,
    *,
    profile: dict[str, Any] | None,
    rounds: int,
) -> tuple[AgentDecision | None, bool]:
    """Принудительная интерпретация в офлайн-пути, когда лимит уточнений исчерпан.

    Returns
    -------
    tuple[AgentDecision | None, bool]
        Решение (или ``None`` при отказе уровня 3) и признак сработавшего лимита.
    """
    if rounds < MAX_CLARIFICATIONS:
        return decision, False
    if not decision.ok or decision.intent != "clarification":
        return decision, False
    forced = force_interpretation(question, data_profile=profile)
    if forced is None:
        return None, True
    return replace(forced, status="ok", source="rules", degraded=True), True


def select_planner(
    use_llm: bool,
    settings: LLMSettings,
) -> LLMPlanner | RuleBasedPlanner:
    """Выбрать планировщик: LLM при явном включении и настроенном провайдере.

    ``use_llm`` не может включить LLM, если она не настроена: без ключа
    приложение остаётся в офлайн-режиме и не делает сетевых вызовов.
    """
    if use_llm and settings.is_configured:
        return LLMPlanner(settings)
    return RuleBasedPlanner()


def _mark(
    session: ConversationState,
    steps: list[str],
    step: str,
) -> None:
    """Записать шаг и в результат запроса, и в память диалога."""
    steps.append(step)
    session.record_trace(step)


def _build_filter_catalog(df: pd.DataFrame) -> dict[str, list[str]]:
    """Каталог сущностей витрины для guard'а фильтров (товары и группы).

    Нужен, чтобы отличить галлюцинированный фильтр модели от честного парафраза
    («кондиционеры» → «Кондиционер») ещё в графе, до исполнения расчёта.
    """
    catalog: dict[str, list[str]] = {}
    for key, column in (("product_filter", PRODUCT), ("group_filter", PRODUCT_GROUP)):
        if column in df.columns:
            catalog[key] = [
                str(value) for value in df[column].dropna().unique() if str(value).strip()
            ]
    return catalog


def process_request(
    question: str,
    use_llm: bool,
    session: ConversationState,
    df: pd.DataFrame,
    profile: dict[str, Any] | None,
    settings: LLMSettings | None = None,
    today: date | None = None,
    history: Sequence[dict[str, str]] | None = None,
    llm_guard: Any = None,
    audit: Any = None,
) -> AssistantResult:
    """Обработать вопрос: план, защита, расчёт и сводка.

    Parameters
    ----------
    question:
        Вопрос пользователя.
    use_llm:
        Флаг «Использовать LLM» (может быть выключен лимитом).
    session:
        Память диалога; обновляется при успешном результате.
    df:
        Очищенная витрина.
    profile:
        Профиль данных для системного промпта.
    settings:
        Настройки LLM; по умолчанию — из окружения.
    today:
        Дата для относительных периодов правил и ``guard_decision``.
    history:
        История сообщений для промпта (в UI — ``st.session_state["history"]``).
    llm_guard:
        Объект с ``before_call``/``after_success`` (протокол
        :class:`onec_analyst.agent.state.LLMCallGuard`). Используется только
        агентным путём: при исчерпании лимита граф уходит в fallback.
    audit:
        ``AuditLog`` для шагов графа; ``None`` — журнал по умолчанию
        (``.mcp_state/audit.jsonl`` / ``ONEC_MCP_AUDIT_FILE``).

    Returns
    -------
    AssistantResult
        Уточнение/отказ/ошибка возвращаются без расчёта; для валидного DSL —
        DataFrame и сводка.

    Raises
    ------
    DispatchError
        Если ``dispatch_intent`` отверг параметры: UI показывает сообщение.

    Notes
    -----
    При ``use_llm=False`` граф не вызывается вообще: решение даёт
    :class:`RuleBasedPlanner`, исполняет его общий пайплайн. Агентный путь
    включается, только когда выбран реальный :class:`LLMPlanner`.
    """
    settings = settings or settings_from_env()
    steps: list[str] = []
    planner = select_planner(use_llm, settings)
    use_graph = use_llm and isinstance(planner, LLMPlanner)
    clarification_limit_applied = False

    # Runtime input guardrail (уровень 2): явные инъекции отсекаются до того,
    # как свободный текст попадёт в LLM/агента. Нейтральный отказ без деталей
    # правил; строки фильтров/сущностей проходят (кейсы GoldSet 044/052).
    guard_verdict = inspect_user_input(question)
    if not guard_verdict.allowed:
        _mark(session, steps, "input_guard")
        return AssistantResult(
            ok=False,
            intent=None,
            error=None,
            result=None,
            summary="",
            payload=None,
            trace=tuple(steps),
            source="rules",
            status="refuse",
            refusal_reason=NEUTRAL_REFUSAL,
            llm_success=False,
        )

    if use_graph:  # агентный путь: один запуск графа на запрос
        from onec_analyst.agent.graph import run_agent_graph
        from onec_analyst.agent.state import initial_state

        state = initial_state(
            question,
            previous_dsl=session.previous_dsl,
            result_entities=session.result_entities,
            today=today,
            clarification_rounds=session.clarification_rounds,
            profile=profile,
            planner=RuleBasedPlanner(),
            guard=llm_guard,
            audit=audit,
            filter_catalog=_build_filter_catalog(df),
        )
        final_state = run_agent_graph(state, settings=settings, guard=llm_guard, audit=audit)
        decision: AgentDecision = final_state.get("decision") or AgentDecision(
            ok=False,
            status="error",
            error=str(final_state.get("error") or "Граф завершился без решения"),
            source="rules",
        )
        steps.extend(str(step) for step in final_state.get("trace") or ())
        for step in steps:
            session.record_trace(step)
        llm_success = bool(final_state.get("llm_success"))
        clarification_limit_applied = bool(decision.degraded)
    else:
        if isinstance(planner, RuleBasedPlanner):
            decision = planner.plan(question, history, profile, today=today)
        else:
            decision = planner.plan(question, history, profile)
        _mark(session, steps, "plan")
        llm_success = decision.source == "llm" and decision.ok
        limited_decision, limit_applied = _offline_clarification_limit_decision(
            question,
            decision,
            profile=profile,
            rounds=session.clarification_rounds,
        )
        if limited_decision is None:
            return AssistantResult(
                ok=False,
                intent=None,
                error=CLARIFICATION_LIMIT_ERROR,
                status="error",
                trace=tuple(steps),
                source="rules",
                llm_success=False,
                clarification_limit_applied=True,
            )
        decision = limited_decision
        clarification_limit_applied = limit_applied

    # Лимит LLM считается по факту успешного вызова, ещё до защиты от подмены.
    # В агентном пути защита нужна только для исполнимого решения: отказ и
    # уточнение не подменяются правилами.
    if not use_graph or decision.status in ("ok", "fallback"):
        decision = guard_decision(
            decision, question, today=today, data_profile=profile
        )
    # Метрика не подменяется планировщиком: правило одно для обоих путей —
    # «по количеству» только при явной просьбе о штуках (см. guard_metric).
    decision = guard_metric(decision, question)
    if not decision.ok and decision.status == "ok":
        # Офлайн-путь исторически оставлял status="ok" у ошибки: выравниваем
        # явный статус, чтобы UI и тесты различали error от ok/clarify.
        decision = replace(decision, status="error")
    _mark(session, steps, "guard")
    if decision.source == "llm" and decision.ok:
        llm_success = True

    base = AssistantResult(
        ok=decision.ok,
        intent=decision.intent,
        params=dict(decision.params or {}),
        dsl=dict(decision.dsl or {}),
        clarification=decision.clarification,
        error=decision.error,
        result=None,
        summary="",
        payload=None,
        trace=tuple(steps),
        source=decision.source,
        raw_response=decision.raw_response,
        llm_request=decision.llm_request,
        llm_success=llm_success,
        status=decision.status,
        refusal_reason=decision.refusal_reason,
        degraded=bool(decision.degraded),
        clarification_limit_applied=clarification_limit_applied,
    )

    if (
        decision.intent == "clarification"
        or not decision.ok
        or decision.status in ("clarify", "refuse", "error")
    ):
        return base

    try:
        execution: ExecutionResult = execute(decision, df, profile)
    except (ValueError, TypeError, KeyError) as exc:
        raise DispatchError(decision, exc) from exc

    _mark(session, steps, "dispatch")
    entities = extract_entities(decision, execution.result)
    session.record_result(decision, entities)
    _mark(session, steps, "summary")

    return AssistantResult(
        ok=True,
        intent=decision.intent,
        params=dict(decision.params or {}),
        dsl=dict(decision.dsl or {}),
        clarification=None,
        error=None,
        result=execution.result,
        summary=execution.summary,
        payload=execution.summary_payload,
        trace=tuple(steps),
        source=decision.source,
        raw_response=decision.raw_response,
        llm_request=decision.llm_request,
        llm_success=llm_success,
        status=decision.status,
        refusal_reason=decision.refusal_reason,
        executed_params=dict(execution.decision.params or {}),
        degraded=bool(decision.degraded),
        clarification_limit_applied=clarification_limit_applied,
    )
