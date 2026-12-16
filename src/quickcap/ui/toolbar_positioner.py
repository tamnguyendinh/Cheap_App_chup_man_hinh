"""Pure edge-clamping placement math for FloatingToolbar and SharePopover."""

from __future__ import annotations

from quickcap.platform_win.types import LogicalRect, ToolbarPlacement

TOOLBAR_GAP_PX = 8
SCREEN_EDGE_MARGIN_PX = 8


def compute_toolbar_placement(
    selection_rect: LogicalRect,
    toolbar_width: int,
    toolbar_height: int,
    screen_width: int,
    screen_height: int,
) -> ToolbarPlacement:
    """Place FloatingToolbar near the selection with priority: below -> above -> inside.

    The returned (x, y) is strictly clamped inside the active screen bounds with
    SCREEN_EDGE_MARGIN_PX margin so the toolbar is never clipped off-screen.
    """
    sel = selection_rect.normalized()
    margin = SCREEN_EDGE_MARGIN_PX
    gap = TOOLBAR_GAP_PX

    max_x = max(margin, screen_width - toolbar_width - margin)
    max_y = max(margin, screen_height - toolbar_height - margin)

    preferred_x = round(sel.x + sel.width) - toolbar_width
    clamped_x = max(margin, min(preferred_x, max_x))

    # Priority 1: below selection right edge
    y_below = round(sel.y + sel.height) + gap
    if y_below >= margin and y_below + toolbar_height <= screen_height - margin:
        return ToolbarPlacement(x=clamped_x, y=y_below, anchor_zone="below")

    # Priority 2: above selection right edge
    y_above = round(sel.y) - gap - toolbar_height
    if y_above >= margin and y_above + toolbar_height <= screen_height - margin:
        return ToolbarPlacement(x=clamped_x, y=y_above, anchor_zone="above")

    # Priority 3: inside selection bottom-right, clamped strictly inside screen
    y_inside = min(
        round(sel.y + sel.height) - toolbar_height - gap,
        screen_height - toolbar_height - margin,
    )
    clamped_y = max(margin, min(y_inside, max_y))
    return ToolbarPlacement(x=clamped_x, y=clamped_y, anchor_zone="inside")


def clamp_popover_position(
    preferred_x: int,
    preferred_y: int,
    popover_width: int,
    popover_height: int,
    screen_width: int,
    screen_height: int,
    *,
    avoid_top: int | None = None,
    avoid_bottom: int | None = None,
    gap: int = 6,
) -> tuple[int, int]:
    """Clamp a child popover's (x, y) within screen bounds, flipping above avoid_top if needed."""
    margin = SCREEN_EDGE_MARGIN_PX
    max_x = max(margin, screen_width - popover_width - margin)
    max_y = max(margin, screen_height - popover_height - margin)
    x = max(margin, min(preferred_x, max_x))

    y_below = max(margin, preferred_y)
    if avoid_bottom is not None:
        y_below = max(y_below, avoid_bottom + gap)

    if y_below + popover_height <= screen_height - margin:
        return (x, y_below)

    if avoid_top is not None:
        y_above = avoid_top - gap - popover_height
        if y_above >= margin:
            return (x, y_above)

    return (x, max(margin, min(preferred_y, max_y)))
