"""Desktop UI, overlay, floating toolbar, share popover, control window, and tray package."""

from quickcap.ui.control_window import ControlWindow
from quickcap.ui.floating_toolbar import DraggablePreviewButton, FloatingToolbar
from quickcap.ui.hotkey_edit import HotkeySequenceEdit
from quickcap.ui.overlay_coordinator import OverlayCoordinator
from quickcap.ui.screen_overlay import ScreenOverlayWindow
from quickcap.ui.share_popover import SharePopover
from quickcap.ui.toolbar_positioner import (
    SCREEN_EDGE_MARGIN_PX,
    TOOLBAR_GAP_PX,
    clamp_popover_position,
    compute_toolbar_placement,
)
from quickcap.ui.tray_controller import TrayController, create_quickcap_icon

__all__ = [
    "ControlWindow",
    "DraggablePreviewButton",
    "FloatingToolbar",
    "HotkeySequenceEdit",
    "OverlayCoordinator",
    "SCREEN_EDGE_MARGIN_PX",
    "ScreenOverlayWindow",
    "SharePopover",
    "TOOLBAR_GAP_PX",
    "TrayController",
    "clamp_popover_position",
    "compute_toolbar_placement",
    "create_quickcap_icon",
]
