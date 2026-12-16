"""Unit tests for FloatingToolbar edge-clamping placement algorithm."""

from __future__ import annotations

from quickcap.platform_win.types import LogicalRect
from quickcap.ui.toolbar_positioner import (
    SCREEN_EDGE_MARGIN_PX,
    TOOLBAR_GAP_PX,
    clamp_popover_position,
    compute_toolbar_placement,
)


def test_toolbar_places_below_right_when_space_available() -> None:
    sel = LogicalRect(x=200, y=150, width=500, height=300)
    placement = compute_toolbar_placement(sel, toolbar_width=420, toolbar_height=44, screen_width=1920, screen_height=1080)
    assert placement.anchor_zone == "below"
    assert placement.x == 200 + 500 - 420
    assert placement.y == 150 + 300 + TOOLBAR_GAP_PX


def test_toolbar_flips_above_when_selection_near_bottom_edge() -> None:
    sel = LogicalRect(x=300, y=700, width=500, height=350)
    placement = compute_toolbar_placement(sel, toolbar_width=420, toolbar_height=44, screen_width=1920, screen_height=1080)
    assert placement.anchor_zone == "above"
    assert placement.y == 700 - TOOLBAR_GAP_PX - 44
    assert placement.y >= SCREEN_EDGE_MARGIN_PX


def test_toolbar_anchors_inside_when_fullscreen_selection() -> None:
    sel = LogicalRect(x=0, y=0, width=1920, height=1080)
    placement = compute_toolbar_placement(sel, toolbar_width=480, toolbar_height=44, screen_width=1920, screen_height=1080)
    assert placement.anchor_zone == "inside"
    assert SCREEN_EDGE_MARGIN_PX <= placement.x <= 1920 - 480 - SCREEN_EDGE_MARGIN_PX
    assert SCREEN_EDGE_MARGIN_PX <= placement.y <= 1080 - 44 - SCREEN_EDGE_MARGIN_PX


def test_toolbar_clamps_horizontal_when_selection_at_left_or_right_edge() -> None:
    left_sel = LogicalRect(x=10, y=100, width=80, height=120)
    left_place = compute_toolbar_placement(left_sel, toolbar_width=460, toolbar_height=44, screen_width=1280, screen_height=720)
    assert left_place.x == SCREEN_EDGE_MARGIN_PX

    right_sel = LogicalRect(x=1200, y=100, width=80, height=120)
    right_place = compute_toolbar_placement(right_sel, toolbar_width=460, toolbar_height=44, screen_width=1280, screen_height=720)
    assert right_place.x == 1280 - 460 - SCREEN_EDGE_MARGIN_PX


def test_toolbar_handles_reverse_drag_unnormalized_selection() -> None:
    sel = LogicalRect(x=700, y=450, width=-500, height=-300)
    placement = compute_toolbar_placement(sel, toolbar_width=420, toolbar_height=44, screen_width=1920, screen_height=1080)
    assert placement.anchor_zone == "below"
    assert placement.x == 700 - 420
    assert placement.y == 450 + TOOLBAR_GAP_PX


def test_popover_clamps_inside_screen() -> None:
    x, y = clamp_popover_position(1800, 1000, popover_width=280, popover_height=260, screen_width=1920, screen_height=1080)
    assert x == 1920 - 280 - SCREEN_EDGE_MARGIN_PX
    assert y == 1080 - 260 - SCREEN_EDGE_MARGIN_PX


def test_popover_respects_toolbar_avoid_rect_below_and_flips_above_near_bottom() -> None:
    # 1. Enough space below Row 2 -> opens cleanly below toolbar without overlap
    x_mid, y_mid = clamp_popover_position(
        preferred_x=500,
        preferred_y=476,
        popover_width=320,
        popover_height=220,
        screen_width=1920,
        screen_height=1080,
        avoid_top=400,
        avoid_bottom=469,
        gap=6,
    )
    assert x_mid == 500
    assert y_mid == 476
    assert y_mid >= 469 + 6

    # 2. Even if preferred_y is inside Row 2, avoid_bottom pushes popover cleanly below toolbar
    _, y_pushed = clamp_popover_position(
        preferred_x=500,
        preferred_y=430,
        popover_width=320,
        popover_height=220,
        screen_width=1920,
        screen_height=1080,
        avoid_top=400,
        avoid_bottom=469,
        gap=6,
    )
    assert y_pushed == 469 + 6

    # 3. Toolbar near bottom edge -> flips cleanly above Row 1 with zero overlap
    x_bot, y_bot = clamp_popover_position(
        preferred_x=1750,
        preferred_y=996,
        popover_width=320,
        popover_height=240,
        screen_width=1920,
        screen_height=1080,
        avoid_top=920,
        avoid_bottom=989,
        gap=6,
    )
    assert x_bot == 1920 - 320 - SCREEN_EDGE_MARGIN_PX
    assert y_bot == 920 - 6 - 240
    assert y_bot + 240 <= 920 - 6
    assert y_bot >= SCREEN_EDGE_MARGIN_PX

    # 4. Very short screen where neither below nor above fits -> clamps safely inside screen
    _, y_tiny = clamp_popover_position(
        preferred_x=200,
        preferred_y=210,
        popover_width=320,
        popover_height=260,
        screen_width=800,
        screen_height=300,
        avoid_top=140,
        avoid_bottom=204,
        gap=6,
    )
    assert SCREEN_EDGE_MARGIN_PX <= y_tiny <= 300 - 260 - SCREEN_EDGE_MARGIN_PX
