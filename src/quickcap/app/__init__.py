"""Application lifecycle, config, logging, autostart, and single-instance services."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from quickcap.app.autostart import (
    AUTOSTART_REG_PATH,
    AUTOSTART_VALUE_NAME,
    STARTUP_APPROVED_ENABLED_BYTES,
    STARTUP_APPROVED_RUN_PATH,
    AutostartReconcileResult,
    AutostartStatus,
    build_autostart_command,
    cleanup_autostart_on_uninstall,
    extract_autostart_executable,
    get_autostart_status,
    is_autostart_enabled,
    is_frozen_runtime,
    is_startup_approved_disabled_bytes,
    reconcile_autostart_on_startup,
    resolve_autostart_executable,
    set_autostart_enabled,
)
from quickcap.app.logging_setup import configure_logging, get_log_dir

if TYPE_CHECKING:
    from quickcap.app.config_store import (
        CONFIG_SCHEMA_VERSION,
        DEFAULT_HOTKEY,
        AppConfig,
        ConfigStore,
    )
    from quickcap.app.single_instance import (
        IPC_SERVER_NAME,
        MUTEX_NAME,
        SingleInstanceGuard,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AppConfig": ("quickcap.app.config_store", "AppConfig"),
    "CONFIG_SCHEMA_VERSION": ("quickcap.app.config_store", "CONFIG_SCHEMA_VERSION"),
    "ConfigStore": ("quickcap.app.config_store", "ConfigStore"),
    "DEFAULT_HOTKEY": ("quickcap.app.config_store", "DEFAULT_HOTKEY"),
    "IPC_SERVER_NAME": ("quickcap.app.single_instance", "IPC_SERVER_NAME"),
    "MUTEX_NAME": ("quickcap.app.single_instance", "MUTEX_NAME"),
    "SingleInstanceGuard": ("quickcap.app.single_instance", "SingleInstanceGuard"),
}

__all__ = [
    "AUTOSTART_REG_PATH",
    "AUTOSTART_VALUE_NAME",
    "AppConfig",
    "AutostartReconcileResult",
    "AutostartStatus",
    "CONFIG_SCHEMA_VERSION",
    "ConfigStore",
    "DEFAULT_HOTKEY",
    "IPC_SERVER_NAME",
    "MUTEX_NAME",
    "STARTUP_APPROVED_ENABLED_BYTES",
    "STARTUP_APPROVED_RUN_PATH",
    "SingleInstanceGuard",
    "build_autostart_command",
    "cleanup_autostart_on_uninstall",
    "configure_logging",
    "extract_autostart_executable",
    "get_autostart_status",
    "get_log_dir",
    "is_autostart_enabled",
    "is_frozen_runtime",
    "is_startup_approved_disabled_bytes",
    "reconcile_autostart_on_startup",
    "resolve_autostart_executable",
    "set_autostart_enabled",
]


def __getattr__(name: str) -> Any:
    """Lazily resolve Qt-dependent app exports so pure-Python CLI flags (e.g. --cleanup-autostart) load zero Qt."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
