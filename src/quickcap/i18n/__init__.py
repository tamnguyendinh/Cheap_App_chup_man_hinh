"""Pure-Python EN/VI internationalization package for QuickCap."""

from quickcap.i18n.en import EN_MESSAGES
from quickcap.i18n.translator import (
    CATALOGS,
    DEFAULT_LANGUAGE,
    LANGUAGE_LABELS,
    SUPPORTED_LANGUAGES,
    I18nManager,
    get_i18n,
    get_language,
    normalize_language,
    set_language,
    tr,
)
from quickcap.i18n.vi import VI_MESSAGES

__all__ = [
    "CATALOGS",
    "DEFAULT_LANGUAGE",
    "EN_MESSAGES",
    "I18nManager",
    "LANGUAGE_LABELS",
    "SUPPORTED_LANGUAGES",
    "VI_MESSAGES",
    "get_i18n",
    "get_language",
    "normalize_language",
    "set_language",
    "tr",
]
