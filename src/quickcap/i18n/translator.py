"""Pure-Python translation manager and safe message lookup for QuickCap."""

from __future__ import annotations

import logging
from typing import Callable

from quickcap.i18n.en import EN_MESSAGES
from quickcap.i18n.vi import VI_MESSAGES

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES: tuple[str, ...] = ("vi", "en")
DEFAULT_LANGUAGE: str = "vi"
LANGUAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("vi", "Tiếng Việt"),
    ("en", "English"),
)
CATALOGS: dict[str, dict[str, str]] = {
    "vi": VI_MESSAGES,
    "en": EN_MESSAGES,
}


def normalize_language(code: object) -> str:
    """Map 'vi'/'vi-VN'/'vi_VN' -> 'vi', 'en'/'en-US'/'en_GB' -> 'en'; invalid -> 'vi'."""
    if not isinstance(code, str):
        return DEFAULT_LANGUAGE
    cleaned = code.strip().lower().replace("_", "-")
    if not cleaned:
        return DEFAULT_LANGUAGE
    primary = cleaned.split("-", 1)[0]
    if primary in SUPPORTED_LANGUAGES:
        return primary
    return DEFAULT_LANGUAGE


class I18nManager:
    """Pure-Python translation manager (NO QObject inheritance for Shiboken shutdown safety)."""

    def __init__(self, initial_language: str = DEFAULT_LANGUAGE) -> None:
        self._language: str = normalize_language(initial_language)
        self._listeners: list[Callable[[str], None]] = []

    @property
    def language(self) -> str:
        return self._language

    def set_language(self, lang: str) -> str:
        normalized = normalize_language(lang)
        if normalized == self._language:
            return self._language
        self._language = normalized
        for callback in list(self._listeners):
            try:
                callback(normalized)
            except Exception as exc:
                logger.warning("i18n listener raised an error during language switch: %s", exc)
        return self._language

    def subscribe(self, callback: Callable[[str], None]) -> Callable[[], None]:
        if callback not in self._listeners:
            self._listeners.append(callback)

        def _unsubscribe() -> None:
            self.unsubscribe(callback)

        return _unsubscribe

    def unsubscribe(self, callback: Callable[[str], None]) -> None:
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    def translate(self, key: str, /, **kwargs: object) -> str:
        active_catalog = CATALOGS.get(self._language, VI_MESSAGES)
        template = active_catalog.get(key)
        if template is None:
            template = VI_MESSAGES.get(key)
        if template is None:
            template = EN_MESSAGES.get(key)
        if template is None:
            logger.warning("Missing i18n key: %s", key)
            return key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError) as exc:
            logger.warning("i18n format error for key '%s' (%s)", key, exc)
            return template


_DEFAULT_I18N = I18nManager(DEFAULT_LANGUAGE)


def get_i18n() -> I18nManager:
    return _DEFAULT_I18N


def get_language() -> str:
    return _DEFAULT_I18N.language


def set_language(lang: str) -> str:
    return _DEFAULT_I18N.set_language(lang)


def tr(key: str, /, **kwargs: object) -> str:
    return _DEFAULT_I18N.translate(key, **kwargs)
