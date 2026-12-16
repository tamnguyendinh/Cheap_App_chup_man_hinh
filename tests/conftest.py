"""Global pytest fixtures ensuring i18n language isolation across tests."""

from __future__ import annotations

import pytest

from quickcap.i18n import DEFAULT_LANGUAGE, set_language


@pytest.fixture(autouse=True)
def _reset_i18n_language():
    """Reset active i18n language to default ('vi') before and after every test."""
    set_language(DEFAULT_LANGUAGE)
    try:
        yield
    finally:
        set_language(DEFAULT_LANGUAGE)
