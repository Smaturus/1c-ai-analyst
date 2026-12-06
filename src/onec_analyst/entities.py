"""Резолюция сущностей по каталогу (ADR 0007: не выдумывать сущности).

Сырая строка из вопроса/DSL сопоставляется с фактическими значениями витрины:
точное совпадение → нормализованное (регистр, ё/е) → lemma-равенство токенов →
fuzzy по леммам токенов.
Fuzzy применяется только к токенам не короче ``MIN_FUZZY_TOKEN`` (короткие —
шум), порог — ``FUZZY_THRESHOLD``. При неоднозначности (≥2 кандидатов) или
отсутствии совпадения возвращается сырая строка: витрина даст честный пустой
результат, а не выдуманную сущность.

Русские падежи («умной колонки» ↔ «умная колонка») снимаются через pymorphy3:
сравнение идёт lemma↔lemma, потому что нормальная форма прилагательного
(«умный») не является подстрокой поверхностного названия («Умная …»).
"""

from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: Порог fuzzy-сходства по токенам.
FUZZY_THRESHOLD = 0.8
#: Fuzzy применяется только к токенам не короче этого (короткие — шум).
MIN_FUZZY_TOKEN = 4

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

_morph: Any | None = None
#: True, если pymorphy3 недоступен — леммы деградируют в surface-токены.
_morph_unavailable: bool = False


def _analyzer() -> Any | None:
    """Ленивый MorphAnalyzer; ``None``, если пакет не установлен в runtime.

    Словарь тяжёлый — грузим при первом вызове. ``ImportError`` не роняет
    граф: падежи временно не снимаются, остаётся прежнее surface/fuzzy.
    """
    global _morph, _morph_unavailable
    if _morph_unavailable:
        return None
    if _morph is None:
        try:
            import pymorphy3
        except ImportError:
            _LOGGER.warning(
                "pymorphy3 не установлен в этом интерпретаторе — "
                "морфология product_filter отключена (surface-only)"
            )
            _morph_unavailable = True
            return None
        _morph = pymorphy3.MorphAnalyzer()
    return _morph


def normalize(text: str) -> str:
    """Нормализация для сравнения: lower, ё→е, схлопнуть пробелы."""
    return " ".join(text.lower().replace("ё", "е").split())


@lru_cache(maxsize=4096)
def lemma_token(token: str) -> str:
    """Лемма одного токена (ё→е). Без pymorphy3 / неизвестное слово — as-is."""
    cleaned = token.lower().replace("ё", "е")
    if not cleaned:
        return cleaned
    morph = _analyzer()
    if morph is None:
        return cleaned
    parsed = morph.parse(cleaned)
    if not parsed:
        return cleaned
    return parsed[0].normal_form.replace("ё", "е")


def lemma_tokens(text: str) -> list[str]:
    """Все lemma-токены текста (включая короткие — для подпоследовательности)."""
    return [lemma_token(token) for token in _TOKEN_RE.findall(normalize(text))]


def _fuzzy_lemma_tokens(text: str) -> list[str]:
    """Lemma-токены не короче ``MIN_FUZZY_TOKEN`` (для fuzzy-резолюции)."""
    return [
        lemma_token(token)
        for token in _TOKEN_RE.findall(normalize(text))
        if len(token) >= MIN_FUZZY_TOKEN
    ]


def is_lemma_subsequence(needle: str, haystack: str) -> bool:
    """Все lemma-токены ``needle`` идут подряд среди lemma-токенов ``haystack``."""
    needle_lemmas = lemma_tokens(needle)
    if not needle_lemmas:
        return False
    haystack_lemmas = lemma_tokens(haystack)
    width = len(needle_lemmas)
    limit = len(haystack_lemmas) - width + 1
    if limit <= 0:
        return False
    for index in range(limit):
        if haystack_lemmas[index : index + width] == needle_lemmas:
            return True
    return False


def matches_entity_text(needle: str, value: str) -> bool:
    """Совпадение фильтра с текстом: surface-подстрока или lemma-подпоследовательность."""
    text = needle.strip()
    if not text or not isinstance(value, str) or not value.strip():
        return False
    if text.casefold() in value.casefold():
        return True
    return is_lemma_subsequence(text, value)


def _token_similarity(left: str, right: str) -> float:
    """Доля lemma-токенов ``left``, совпавших (точно или fuzzy) с ``right``."""
    left_tokens, right_tokens = _fuzzy_lemma_tokens(left), _fuzzy_lemma_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    hits = sum(
        1
        for token in left_tokens
        if any(
            token == other
            or difflib.SequenceMatcher(None, token, other).ratio() >= FUZZY_THRESHOLD
            for other in right_tokens
        )
    )
    return hits / len(left_tokens)


@dataclass(frozen=True)
class Resolution:
    """Результат резолюции: что подставить и как это получено."""

    value: str
    matched: str | None = None
    how: str | None = None
    score: float = 0.0

    @property
    def resolved(self) -> bool:
        return self.matched is not None


def _say(raw: str, name: str, how: str, score: float) -> Resolution:
    _LOGGER.info("resolved %r -> %r (%s %.2f)", raw, name, how, score)
    return Resolution(name, name, how, score)


def resolve_entity(raw: str, catalog: Sequence[str]) -> Resolution:
    """Сопоставить сырую строку с каталогом: exact → normalized → lemma → fuzzy.

    При неоднозначности (≥2 кандидатов) или отсутствии совпадения возвращает
    сырую строку (``resolved=False``).
    """
    text = normalize(raw)
    names = [name for name in catalog if isinstance(name, str) and name.strip()]
    if not text or not names:
        return Resolution(raw)

    if any(name == raw.strip() for name in names):
        return _say(raw, raw.strip(), "exact", 1.0)

    for name in names:
        if normalize(name) == text:
            return _say(raw, name, "normalized", 1.0)

    needle_lemmas = lemma_tokens(raw)
    if needle_lemmas:
        lemma_hits = [name for name in names if lemma_tokens(name) == needle_lemmas]
        if len(lemma_hits) == 1:
            return _say(raw, lemma_hits[0], "lemma", 1.0)
        if len(lemma_hits) > 1:
            _LOGGER.warning("ambiguous lemma entity %r: %s", raw, lemma_hits)
            return Resolution(raw)

    scored = [(name, _token_similarity(text, normalize(name))) for name in names]
    best = [(name, score) for name, score in scored if score >= FUZZY_THRESHOLD]
    if len(best) == 1:
        name, score = best[0]
        return _say(raw, name, "fuzzy", score)
    if len(best) > 1:
        _LOGGER.warning("ambiguous entity %r: %s", raw, [name for name, _ in best])
    return Resolution(raw)


__all__ = [
    "FUZZY_THRESHOLD",
    "MIN_FUZZY_TOKEN",
    "Resolution",
    "is_lemma_subsequence",
    "lemma_token",
    "lemma_tokens",
    "matches_entity_text",
    "normalize",
    "resolve_entity",
]
