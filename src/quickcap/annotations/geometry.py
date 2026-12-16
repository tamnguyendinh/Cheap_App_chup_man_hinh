"""Pure vector annotation geometry: hit-testing, handle resizing, constraints, and arrow math."""

from __future__ import annotations

from dataclasses import replace
import math

from quickcap.annotations.models import (
    AnnotationItem,
    ArrowAnnotation,
    EllipseAnnotation,
    HandleKind,
    HighlighterAnnotation,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
)
from quickcap.platform_win.types import LogicalRect

HANDLE_SIZE_PX = 8.0
HIT_TOLERANCE_PX = 7.0
MIN_SHAPE_SIZE_PX = 6.0
MIN_TEXT_WIDTH_PX = 80.0
MIN_TEXT_HEIGHT_PX = 28.0


def constrain_rect_drag(
    anchor_x: float,
    anchor_y: float,
    curr_x: float,
    curr_y: float,
    keep_square: bool,
) -> LogicalRect:
    """Compute a normalized LogicalRect from an anchor point to current pointer position."""
    dx = curr_x - anchor_x
    dy = curr_y - anchor_y
    if keep_square:
        side = max(abs(dx), abs(dy))
        dx = math.copysign(side, dx) if dx != 0.0 else side
        dy = math.copysign(side, dy) if dy != 0.0 else side
    return LogicalRect(x=anchor_x, y=anchor_y, width=dx, height=dy).normalized()


def constrain_arrow_drag(
    start_x: float,
    start_y: float,
    curr_x: float,
    curr_y: float,
    snap_45_deg: bool,
) -> tuple[float, float]:
    """Compute arrow endpoint, optionally snapped to 45-degree angle increments."""
    if not snap_45_deg:
        return (curr_x, curr_y)
    dx = curr_x - start_x
    dy = curr_y - start_y
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return (start_x, start_y)
    step = math.pi / 4.0
    snapped_angle = round(math.atan2(dy, dx) / step) * step
    return (
        start_x + length * math.cos(snapped_angle),
        start_y + length * math.sin(snapped_angle),
    )


def compute_arrow_head_polygon(
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    stroke_width: int,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Compute the 3 vertices (tip, left_wing, right_wing) of an arrow head.

    Automatically shrinks head length for short arrows so the arrowhead never inverts.
    """
    dx = end_x - start_x
    dy = end_y - start_y
    length = math.hypot(dx, dy)
    if length < 1e-6:
        tip = (end_x, end_y)
        return (tip, tip, tip)

    head_len = max(12.0, stroke_width * 3.8)
    if length < head_len * 1.2:
        head_len = max(6.0, length * 0.6)
        if head_len > length:
            head_len = length

    ux = dx / length
    uy = dy / length
    px = -uy
    py = ux

    half_width = head_len * 0.45
    base_x = end_x - ux * head_len
    base_y = end_y - uy * head_len

    tip = (end_x, end_y)
    wing_a = (base_x + px * half_width, base_y + py * half_width)
    wing_b = (base_x - px * half_width, base_y - py * half_width)
    return (tip, wing_a, wing_b)


def distance_point_to_segment(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    """Return shortest Euclidean distance from point (px, py) to segment (x1, y1)-(x2, y2)."""
    dx = x2 - x1
    dy = y2 - y1
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = ((px - x1) * dx + (py - y1) * dy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _point_in_triangle(
    px: float,
    py: float,
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> bool:
    def _sign(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (a[0] - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (a[1] - c[1])

    pt = (px, py)
    d1 = _sign(pt, p0, p1)
    d2 = _sign(pt, p1, p2)
    d3 = _sign(pt, p2, p0)
    has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (has_neg and has_pos)


def get_item_bounds(item: AnnotationItem) -> LogicalRect:
    """Return the normalized axis-aligned bounding box of any annotation item."""
    if isinstance(item, ArrowAnnotation):
        left = min(item.start_x, item.end_x)
        top = min(item.start_y, item.end_y)
        return LogicalRect(
            x=left,
            y=top,
            width=abs(item.end_x - item.start_x),
            height=abs(item.end_y - item.start_y),
        )
    return LogicalRect(x=item.x, y=item.y, width=item.width, height=item.height).normalized()


def get_item_handles(item: AnnotationItem) -> dict[HandleKind, tuple[float, float]]:
    """Return interactive resize handle positions (8 for boxes/text, 2 for arrows)."""
    if isinstance(item, ArrowAnnotation):
        return {
            HandleKind.ARROW_START: (item.start_x, item.start_y),
            HandleKind.ARROW_END: (item.end_x, item.end_y),
        }

    rect = get_item_bounds(item)
    left = rect.x
    right = rect.right
    top = rect.y
    bottom = rect.bottom
    mid_x = left + rect.width * 0.5
    mid_y = top + rect.height * 0.5
    return {
        HandleKind.TOP_LEFT: (left, top),
        HandleKind.TOP: (mid_x, top),
        HandleKind.TOP_RIGHT: (right, top),
        HandleKind.RIGHT: (right, mid_y),
        HandleKind.BOTTOM_RIGHT: (right, bottom),
        HandleKind.BOTTOM: (mid_x, bottom),
        HandleKind.BOTTOM_LEFT: (left, bottom),
        HandleKind.LEFT: (left, mid_y),
    }


def hit_test_handle(
    item: AnnotationItem,
    px: float,
    py: float,
    tolerance: float = HIT_TOLERANCE_PX,
) -> HandleKind:
    """Return the nearest matching resize handle within tolerance, or HandleKind.NONE."""
    best_kind = HandleKind.NONE
    best_dist = tolerance
    for kind, (hx, hy) in get_item_handles(item).items():
        dist = math.hypot(px - hx, py - hy)
        if dist <= best_dist:
            best_dist = dist
            best_kind = kind
    return best_kind


def hit_test_item(
    item: AnnotationItem,
    px: float,
    py: float,
    tolerance: float = HIT_TOLERANCE_PX,
) -> bool:
    """Return True if point (px, py) hits the annotation item's geometry or handles."""
    if hit_test_handle(item, px, py, tolerance) != HandleKind.NONE:
        return True

    if isinstance(item, (TextAnnotation, HighlighterAnnotation, MosaicAnnotation)):
        rect = get_item_bounds(item)
        return (
            rect.x - tolerance <= px <= rect.right + tolerance
            and rect.y - tolerance <= py <= rect.bottom + tolerance
        )

    if isinstance(item, ArrowAnnotation):
        eff_tol = max(tolerance, item.style.stroke_width * 0.6 + 3.0)
        if (
            distance_point_to_segment(px, py, item.start_x, item.start_y, item.end_x, item.end_y)
            <= eff_tol
        ):
            return True
        p0, p1, p2 = compute_arrow_head_polygon(
            item.start_x, item.start_y, item.end_x, item.end_y, item.style.stroke_width
        )
        return _point_in_triangle(px, py, p0, p1, p2)

    if isinstance(item, RectAnnotation):
        rect = get_item_bounds(item)
        eff_tol = max(tolerance, item.style.stroke_width * 0.5 + 3.0)
        in_outer = (
            rect.x - eff_tol <= px <= rect.right + eff_tol
            and rect.y - eff_tol <= py <= rect.bottom + eff_tol
        )
        if not in_outer:
            return False
        if rect.width <= eff_tol * 2.0 or rect.height <= eff_tol * 2.0:
            return True
        strictly_inside = (
            rect.x + eff_tol < px < rect.right - eff_tol
            and rect.y + eff_tol < py < rect.bottom - eff_tol
        )
        return not strictly_inside

    if isinstance(item, EllipseAnnotation):
        rect = get_item_bounds(item)
        eff_tol = max(tolerance, item.style.stroke_width * 0.5 + 3.0)
        rx = max(rect.width * 0.5, 1.0)
        ry = max(rect.height * 0.5, 1.0)
        cx = rect.x + rect.width * 0.5
        cy = rect.y + rect.height * 0.5
        dx = px - cx
        dy = py - cy

        outer_rx = rx + eff_tol
        outer_ry = ry + eff_tol
        outer_val = (dx / outer_rx) ** 2 + (dy / outer_ry) ** 2
        if outer_val > 1.0:
            return False
        inner_rx = rx - eff_tol
        inner_ry = ry - eff_tol
        if inner_rx <= 0.0 or inner_ry <= 0.0:
            return True
        inner_val = (dx / inner_rx) ** 2 + (dy / inner_ry) ** 2
        return inner_val >= 1.0

    return False


def apply_handle_resize(
    item: AnnotationItem,
    handle: HandleKind,
    new_x: float,
    new_y: float,
    keep_aspect: bool = False,
) -> AnnotationItem:
    """Return a normalized resized copy of item after dragging the specified handle."""
    if handle in (HandleKind.NONE, HandleKind.MOVE):
        return item

    if isinstance(item, ArrowAnnotation):
        if handle == HandleKind.ARROW_START:
            sx, sy = constrain_arrow_drag(item.end_x, item.end_y, new_x, new_y, keep_aspect)
            return replace(item, start_x=sx, start_y=sy)
        if handle == HandleKind.ARROW_END:
            ex, ey = constrain_arrow_drag(item.start_x, item.start_y, new_x, new_y, keep_aspect)
            return replace(item, end_x=ex, end_y=ey)
        return item

    rect = get_item_bounds(item)
    left = rect.x
    top = rect.y
    right = rect.right
    bottom = rect.bottom
    min_w = MIN_TEXT_WIDTH_PX if isinstance(item, TextAnnotation) else MIN_SHAPE_SIZE_PX
    min_h = MIN_TEXT_HEIGHT_PX if isinstance(item, TextAnnotation) else MIN_SHAPE_SIZE_PX

    corner_anchors: dict[HandleKind, tuple[float, float]] = {
        HandleKind.TOP_LEFT: (right, bottom),
        HandleKind.TOP_RIGHT: (left, bottom),
        HandleKind.BOTTOM_RIGHT: (left, top),
        HandleKind.BOTTOM_LEFT: (right, top),
    }

    if handle in corner_anchors:
        anchor_x, anchor_y = corner_anchors[handle]
        dx = new_x - anchor_x
        dy = new_y - anchor_y
        if keep_aspect:
            aspect = rect.width / rect.height if rect.height > 1e-6 else 1.0
            if abs(dx) / max(aspect, 1e-6) >= abs(dy):
                target_w = abs(dx)
                target_h = target_w / max(aspect, 1e-6)
            else:
                target_h = abs(dy)
                target_w = target_h * aspect
            dx = math.copysign(target_w, dx) if dx != 0.0 else target_w
            dy = math.copysign(target_h, dy) if dy != 0.0 else target_h
        if abs(dx) < min_w:
            dx = math.copysign(min_w, dx) if dx != 0.0 else (
                -min_w if handle in (HandleKind.TOP_LEFT, HandleKind.BOTTOM_LEFT) else min_w
            )
        if abs(dy) < min_h:
            dy = math.copysign(min_h, dy) if dy != 0.0 else (
                -min_h if handle in (HandleKind.TOP_LEFT, HandleKind.TOP_RIGHT) else min_h
            )
        resized = LogicalRect(x=anchor_x, y=anchor_y, width=dx, height=dy).normalized()
        return replace(item, x=resized.x, y=resized.y, width=resized.width, height=resized.height)

    # Edge handles: allow dragging cleanly without ever producing negative or sub-minimum size
    if handle == HandleKind.LEFT:
        if new_x <= right - min_w:
            left = new_x
        elif new_x >= right + min_w:
            left, right = right, new_x
        else:
            left = right - min_w
    elif handle == HandleKind.RIGHT:
        if new_x >= left + min_w:
            right = new_x
        elif new_x <= left - min_w:
            left, right = new_x, left
        else:
            right = left + min_w
    elif handle == HandleKind.TOP:
        if new_y <= bottom - min_h:
            top = new_y
        elif new_y >= bottom + min_h:
            top, bottom = bottom, new_y
        else:
            top = bottom - min_h
    elif handle == HandleKind.BOTTOM:
        if new_y >= top + min_h:
            bottom = new_y
        elif new_y <= top - min_h:
            top, bottom = new_y, top
        else:
            bottom = top + min_h

    resized = LogicalRect(x=left, y=top, width=right - left, height=bottom - top).normalized()
    return replace(item, x=resized.x, y=resized.y, width=resized.width, height=resized.height)


def translate_item(item: AnnotationItem, dx: float, dy: float) -> AnnotationItem:
    """Return a copy of item shifted by (dx, dy)."""
    if dx == 0.0 and dy == 0.0:
        return item
    if isinstance(item, ArrowAnnotation):
        return replace(
            item,
            start_x=item.start_x + dx,
            start_y=item.start_y + dy,
            end_x=item.end_x + dx,
            end_y=item.end_y + dy,
        )
    return replace(item, x=item.x + dx, y=item.y + dy)
