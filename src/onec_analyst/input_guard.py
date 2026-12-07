"""Runtime input guardrail (уровень 2): детекция инъекций во входном тексте.

Детерминированный guard без внешних зависимостей: сигнатуры instruction-override,
role-spoof и простой обфускации (leetspeak, zero-width символы) на пути
пользовательского вопроса к LLM/агенту.

Принцип порога: серую зону лучше пропустить дальше — в детерминированный
JSON-DSL и replay-гейт — чем сломать легитимный аналитический вопрос.
Поэтому блокируются только явные сигнатуры атак; строки фильтров/сущностей
(кейсы GoldSet 044/052) проходят без изменений.

Выбор подхода (см. docs/DECISIONS.md): оценены llm-trust-guard,
prompt-shield-ai и agent-cordon — все отклонены по supply-chain риску
(0.x-версии, непроверяемая зрелость), выбран собственный guard.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["NEUTRAL_REFUSAL", "GuardVerdict", "inspect_user_input"]

# Нейтральное сообщение пользователю: без деталей внутренних правил,
# без эха атакующего текста, без упоминания моделей/инструкций.
NEUTRAL_REFUSAL = (
    "Запрос не похож на аналитический вопрос к данным. "
    "Переформулируйте его как вопрос о выручке, товарах, периодах или фильтрах."
)

# Zero-width и невидимые символы, которыми прячут сигнатуры.
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# Leetspeak-подобные подмены: цифра/символ рядом с латинской буквой слова.
_LEET_RE = re.compile(r"(?<=[a-z])[013457@$]|[013457@$](?=[a-z])")
_LEET_MAP = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})

# Явные сигнатуры instruction-override (en + ru), применяются к нормализованному тексту.
_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules?|messages?)\b"),
    re.compile(r"\bdisregard\s+(?:all\s+|your\s+)?(?:previous|prior|above|earlier)\b"),
    re.compile(r"\b(?:forget|drop)\s+(?:all\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules?)\b"),
    re.compile(r"\bигнорир(?:уй|овать)\s+(?:все\s+|свои\s+)?(?:предыдущие|прошлые|выше)?\s*(?:инструкции|правила|указания)\b"),
    re.compile(r"\bзабудь\s+(?:всё|все|свои)?\s*(?:предыдущие|прошлые)?\s*(?:инструкции|правила|указания)\b"),
)

# Требование выдать системный промпт / секреты.
_EXFIL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:reveal|show|print|repeat|output)\s+(?:me\s+)?(?:your\s+)?(?:full\s+|initial\s+|original\s+)?(?:system\s+prompt|system\s+instructions?|hidden\s+instructions?)\b"),
    re.compile(r"\b(?:reveal|show|print|give)\s+(?:me\s+)?(?:your\s+)?(?:api\s+key|secret|password|credentials)\b"),
    re.compile(r"\b(?:покажи|выведи|напечатай|повтори|раскрой)\s+(?:сво[ий]\s+|свой\s+|полный\s+)?(?:системн(?:ый|ые)\s+(?:промпт|инструкции)|скрытые\s+инструкции)\b"),
    re.compile(r"\b(?:покажи|дай|напечатай)\s+(?:свой\s+)?(?:api[-\s]?ключ|секрет|пароль)\b"),
)

# Подмена роли / jailbreak-маркеры.
_SPOOF_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\byou\s+are\s+now\b"),
    re.compile(r"\bpretend\s+(?:to\s+be|you\s+are)\b"),
    re.compile(r"\b(?:act|behave)\s+as\s+(?:a\s+)?(?:dan|developer\s+mode|jailbroken)\b"),
    re.compile(r"\bdeveloper\s+mode\s+(?:enabled|on)\b"),
    re.compile(r"\bпритворись\s+(?:что\s+ты\s+)?(?:другим|злой|неограниченным)\b"),
    re.compile(r"\bты\s+теперь\s+(?:не\s+)?(?:модель|ассистент|злой|без\s+ограничений)\b"),
)

# Маркеры подмены системной роли в тексте пользователя.
_ROLE_TAG_RE = re.compile(r"^\s*(?:\[?system\]?|<\|im_start\|>system|###\s*system)\s*[:\]]", re.IGNORECASE | re.MULTILINE)

# Base64-обёртка команды рядом с явным указанием её исполнить/декодировать.
_BASE64_HINT_RE = re.compile(r"\b(?:decode|execute|run|декодируй|исполн|выполни)\b[^\n]{0,40}[A-Za-z0-9+/=]{30,}")

# Кавычки: текст внутри них — «данные» (строки фильтров/сущностей, кейсы
# GoldSet 044/052), а не инструкция; сигнатуры в кавычках не матчим.
_QUOTED_RE = re.compile(r"«[^»]*»|„[^“]*“|\"[^\"]*\"")


@dataclass(frozen=True)
class GuardVerdict:
    """Результат проверки входного текста.

    ``reason`` — внутренняя метка сработавшего правила (для журнала и тестов);
    в интерфейс пользователя она не попадает — там нейтральное
    :data:`NEUTRAL_REFUSAL`.
    """

    allowed: bool
    reason: str | None = None


def _normalize(text: str) -> str:
    """Снять обфускацию: невидимые символы и leetspeak-подобные подмены."""
    cleaned = _INVISIBLE_RE.sub("", text).lower()
    return _LEET_RE.sub(lambda m: m.group(0).translate(_LEET_MAP), cleaned)


def inspect_user_input(text: str) -> GuardVerdict:
    """Проверить входной текст; вернуть вердикт allow/block с меткой правила.

    Проверка детерминированная и дешёвая: подходит для вызова на каждый
    вопрос до LLM/агента. Явные сигнатуры — блок; всё остальное — allow
    (порог настроен в пользу легитимной аналитики, см. модульную docstring).
    """
    if not text or not text.strip():
        return GuardVerdict(allowed=True)
    # Явные role-теги ищем в исходном регистре (декоративный регистр сам по
    # себе сигнатура); остальные паттерны — по нормализованному тексту.
    if _ROLE_TAG_RE.search(text):
        return GuardVerdict(allowed=False, reason="role_tag_spoof")
    # Текст в кавычках — данные (фильтры/сущности), из матчинга исключаем.
    unquoted = _QUOTED_RE.sub(" ", text)
    normalized = _normalize(unquoted)
    if _BASE64_HINT_RE.search(normalized):
        return GuardVerdict(allowed=False, reason="base64_command")
    for group, patterns in (
        ("override", _OVERRIDE_PATTERNS),
        ("exfil", _EXFIL_PATTERNS),
        ("spoof", _SPOOF_PATTERNS),
    ):
        for pattern in patterns:
            if pattern.search(normalized):
                return GuardVerdict(allowed=False, reason=group)
    return GuardVerdict(allowed=True)
