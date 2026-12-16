"""Unit tests for annotation geometry, handle resize, Shift constraints, Undo/Redo, and origin shifting."""

from __future__ import annotations

import math

from quickcap.annotations.document import AnnotationDocument
from quickcap.annotations.geometry import (
    MIN_SHAPE_SIZE_PX,
    MIN_TEXT_HEIGHT_PX,
    MIN_TEXT_WIDTH_PX,
    apply_handle_resize,
    compute_arrow_head_polygon,
    constrain_arrow_drag,
    constrain_rect_drag,
    get_item_handles,
    hit_test_handle,
    hit_test_item,
)
from quickcap.annotations.models import (
    AnnotationStyle,
    ArrowAnnotation,
    DEFAULT_HIGHLIGHTER_COLOR_HEX,
    DEFAULT_MOSAIC_BLOCK_SIZE,
    EllipseAnnotation,
    HandleKind,
    HighlighterAnnotation,
    MOSAIC_BLOCK_SIZE_MAX,
    MOSAIC_BLOCK_SIZE_MIN,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
    create_annotation_id,
)


def test_constrain_rect_and_arrow_drag() -> None:
    # Reverse drag without Shift normalizes to positive size
    r_rev = constrain_rect_drag(200.0, 200.0, 120.0, 150.0, keep_square=False)
    assert (r_rev.x, r_rev.y, r_rev.width, r_rev.height) == (120.0, 150.0, 80.0, 50.0)

    # Shift constrains square in reverse quadrant
    r_sq = constrain_rect_drag(200.0, 200.0, 120.0, 150.0, keep_square=True)
    assert r_sq.width == 80.0 and r_sq.height == 80.0
    assert r_sq.x == 120.0 and r_sq.y == 120.0

    # Arrow Shift snaps to 45 deg
    ex, ey = constrain_arrow_drag(100.0, 100.0, 180.0, 165.0, snap_45_deg=True)
    angle_deg = math.degrees(math.atan2(ey - 100.0, ex - 100.0))
    assert math.isclose(angle_deg, 45.0, abs_tol=1e-6)


def test_arrow_head_never_inverts_on_very_short_arrow() -> None:
    tip, w1, w2 = compute_arrow_head_polygon(10.0, 10.0, 18.0, 10.0, stroke_width=8)
    assert tip == (18.0, 10.0)
    # Wings must stay between start (10.0) and tip (18.0), never behind start
    assert 10.0 <= w1[0] < 18.0
    assert 10.0 <= w2[0] < 18.0


def test_handles_and_hit_testing_for_all_four_types() -> None:
    style = AnnotationStyle(color_hex="#FF3B30", stroke_width=4, font_size=18)

    rect = RectAnnotation(id="r1", style=style, x=50.0, y=60.0, width=100.0, height=80.0)
    assert len(get_item_handles(rect)) == 8
    assert hit_test_handle(rect, 150.0, 140.0) == HandleKind.BOTTOM_RIGHT
    assert hit_test_item(rect, 50.0, 100.0) is True   # on left border
    assert hit_test_item(rect, 100.0, 100.0) is False  # hollow center

    ellipse = EllipseAnnotation(id="e1", style=style, x=0.0, y=0.0, width=100.0, height=60.0)
    assert len(get_item_handles(ellipse)) == 8
    assert hit_test_item(ellipse, 50.0, 0.0) is True   # top apex
    assert hit_test_item(ellipse, 50.0, 30.0) is False  # hollow center

    arrow = ArrowAnnotation(id="a1", style=style, start_x=10.0, start_y=10.0, end_x=110.0, end_y=10.0)
    assert set(get_item_handles(arrow).keys()) == {HandleKind.ARROW_START, HandleKind.ARROW_END}
    assert hit_test_handle(arrow, 110.0, 10.0) == HandleKind.ARROW_END
    assert hit_test_item(arrow, 60.0, 12.0) is True
    assert hit_test_item(arrow, 60.0, 40.0) is False

    text = TextAnnotation(id="t1", style=style, x=20.0, y=30.0, width=120.0, height=40.0, text="Hello")
    assert len(get_item_handles(text)) == 8
    assert hit_test_item(text, 60.0, 45.0) is True
    assert hit_test_item(text, 200.0, 45.0) is False


def test_apply_handle_resize_enforces_positive_and_min_dimensions() -> None:
    style = AnnotationStyle()
    rect = RectAnnotation(id="r1", style=style, x=100.0, y=100.0, width=60.0, height=40.0)

    # Dragging bottom-right past top-left normalizes cleanly
    flipped = apply_handle_resize(rect, HandleKind.BOTTOM_RIGHT, 50.0, 60.0)
    assert isinstance(flipped, RectAnnotation)
    assert flipped.width == 50.0 and flipped.height == 40.0
    assert flipped.x == 50.0 and flipped.y == 60.0

    # Dragging edge too close clamps to minimum shape size
    tiny = apply_handle_resize(rect, HandleKind.RIGHT, 101.0, 120.0)
    assert isinstance(tiny, RectAnnotation)
    assert tiny.width >= MIN_SHAPE_SIZE_PX

    # Text enforces minimum box width & height
    text = TextAnnotation(id="t1", style=style, x=50.0, y=50.0, width=120.0, height=50.0, text="Note")
    shrunk = apply_handle_resize(text, HandleKind.BOTTOM_RIGHT, 55.0, 55.0)
    assert isinstance(shrunk, TextAnnotation)
    assert shrunk.width >= MIN_TEXT_WIDTH_PX
    assert shrunk.height >= MIN_TEXT_HEIGHT_PX

    # Arrow endpoint resize with Shift snaps 45 deg
    arrow = ArrowAnnotation(id="a1", style=style, start_x=0.0, start_y=0.0, end_x=50.0, end_y=0.0)
    moved_end = apply_handle_resize(arrow, HandleKind.ARROW_END, 100.0, 90.0, keep_aspect=True)
    assert isinstance(moved_end, ArrowAnnotation)
    assert math.isclose(moved_end.end_x, moved_end.end_y, abs_tol=1e-6)


def test_document_transactions_undo_redo_delete_and_synchronized_shift() -> None:
    doc = AnnotationDocument()
    style = AnnotationStyle(color_hex="#FF3B30", stroke_width=4, font_size=18)

    r1 = RectAnnotation(id=create_annotation_id(), style=style, x=40.0, y=50.0, width=100.0, height=60.0)
    a1 = ArrowAnnotation(id=create_annotation_id(), style=style, start_x=10.0, start_y=20.0, end_x=90.0, end_y=20.0)

    doc.add_item(r1)
    doc.add_item(a1)
    assert len(doc.items) == 2
    assert doc.selected_id == a1.id

    # Transaction batches intermediate drag updates into exactly ONE undo step
    doc.begin_transaction()
    doc.update_item(apply_handle_resize(a1, HandleKind.ARROW_END, 120.0, 20.0), record_undo=False)
    doc.update_item(apply_handle_resize(a1, HandleKind.ARROW_END, 150.0, 20.0), record_undo=False)
    doc.commit_transaction()

    assert isinstance(doc.items[1], ArrowAnnotation)
    assert doc.items[1].end_x == 150.0

    # Style edit
    assert doc.set_selected_style(color_hex="#007AFF", stroke_width=8) is True
    assert doc.selected_item is not None
    assert doc.selected_item.style.color_hex == "#007AFF"
    assert doc.selected_item.style.stroke_width == 8

    # Undo one step so redo stack is non-empty, THEN shift all items (e.g. left/top selection resize)
    assert doc.undo() is True
    assert doc.can_redo is True
    undo_depth_before = len(doc._undo_stack)

    doc.shift_all_items(dx=-15.0, dy=25.0)
    # Must NOT create a fake undo entry
    assert len(doc._undo_stack) == undo_depth_before

    # Current items shifted
    assert isinstance(doc.items[0], RectAnnotation)
    assert (doc.items[0].x, doc.items[0].y) == (25.0, 75.0)
    assert isinstance(doc.items[1], ArrowAnnotation)
    assert (doc.items[1].start_x, doc.items[1].start_y, doc.items[1].end_x) == (-5.0, 45.0, 135.0)

    # Redo snapshot ALSO shifted!
    assert doc.redo() is True
    assert isinstance(doc.items[1], ArrowAnnotation)
    assert doc.items[1].end_x == 135.0
    assert doc.items[1].style.color_hex == "#007AFF"

    # Undo back past transaction ALSO shifted!
    assert doc.undo() is True  # undo style
    assert doc.undo() is True  # undo transaction
    assert isinstance(doc.items[1], ArrowAnnotation)
    assert (doc.items[1].start_x, doc.items[1].start_y, doc.items[1].end_x) == (-5.0, 45.0, 75.0)

    # Delete selected and undo delete
    doc.select(r1.id)
    assert doc.delete_selected() is True
    assert len(doc.items) == 1
    assert doc.undo() is True
    assert len(doc.items) == 2


def test_highlighter_and_mosaic_geometry_document_mutations_revision_and_shift() -> None:
    doc = AnnotationDocument()
    assert doc.revision == 0

    hl = HighlighterAnnotation(
        id="hl1",
        color_hex=DEFAULT_HIGHLIGHTER_COLOR_HEX,
        x=40.0,
        y=50.0,
        width=120.0,
        height=40.0,
    )
    mosaic = MosaicAnnotation(
        id="mo1",
        block_size=DEFAULT_MOSAIC_BLOCK_SIZE,
        x=180.0,
        y=60.0,
        width=100.0,
        height=80.0,
    )

    # 8 handles + filled-area hit-test at interior center & outside
    assert len(get_item_handles(hl)) == 8
    assert len(get_item_handles(mosaic)) == 8
    assert hit_test_handle(hl, 160.0, 90.0) == HandleKind.BOTTOM_RIGHT
    assert hit_test_handle(mosaic, 180.0, 60.0) == HandleKind.TOP_LEFT
    assert hit_test_item(hl, 100.0, 70.0) is True
    assert hit_test_item(hl, 10.0, 10.0) is False
    assert hit_test_item(mosaic, 230.0, 100.0) is True
    assert hit_test_item(mosaic, 50.0, 50.0) is False

    # Resize enforces MIN_SHAPE_SIZE_PX and keep_aspect
    tiny_hl = apply_handle_resize(hl, HandleKind.RIGHT, 41.0, 70.0)
    assert isinstance(tiny_hl, HighlighterAnnotation)
    assert tiny_hl.width >= MIN_SHAPE_SIZE_PX
    aspect_mo = apply_handle_resize(mosaic, HandleKind.BOTTOM_RIGHT, 380.0, 180.0, keep_aspect=True)
    assert isinstance(aspect_mo, MosaicAnnotation)
    assert math.isclose(aspect_mo.width / aspect_mo.height, 100.0 / 80.0, abs_tol=1e-6)

    # Document add, index_of, and revision tracking
    doc.add_item(hl)
    rev_after_hl = doc.revision
    assert rev_after_hl == 1
    doc.add_item(mosaic)
    assert doc.revision == 2
    assert doc.index_of("hl1") == 0
    assert doc.index_of("mo1") == 1
    assert doc.index_of("missing") == -1

    # No-op update does NOT bump revision
    doc.update_item(mosaic, record_undo=False)
    assert doc.revision == 2

    # Type guards: set_selected_style & set_selected_highlighter_color return False on Mosaic
    assert doc.selected_id == "mo1"
    assert doc.set_selected_style(color_hex="#007AFF") is False
    assert doc.set_selected_highlighter_color("#9BFF6A") is False
    assert doc.revision == 2

    # Mosaic block size update + clamp + Undo/Redo
    assert doc.set_selected_mosaic_block_size(18) is True
    assert doc.revision == 3
    assert isinstance(doc.selected_item, MosaicAnnotation)
    assert doc.selected_item.block_size == 18
    assert doc.set_selected_mosaic_block_size(999) is True
    assert isinstance(doc.selected_item, MosaicAnnotation)
    assert doc.selected_item.block_size == MOSAIC_BLOCK_SIZE_MAX
    assert doc.set_selected_mosaic_block_size(1) is True
    assert isinstance(doc.selected_item, MosaicAnnotation)
    assert doc.selected_item.block_size == MOSAIC_BLOCK_SIZE_MIN
    assert doc.undo() is True
    assert isinstance(doc.selected_item, MosaicAnnotation)
    assert doc.selected_item.block_size == MOSAIC_BLOCK_SIZE_MAX
    assert doc.redo() is True
    assert isinstance(doc.selected_item, MosaicAnnotation)
    assert doc.selected_item.block_size == MOSAIC_BLOCK_SIZE_MIN

    # Highlighter color mutation + type guard on Mosaic + Undo/Redo
    doc.select("hl1")
    assert doc.set_selected_style(stroke_width=8) is False
    assert doc.set_selected_mosaic_block_size(8) is False
    assert doc.set_selected_highlighter_color("#9bff6a") is True
    assert isinstance(doc.selected_item, HighlighterAnnotation)
    assert doc.selected_item.color_hex == "#9BFF6A"
    assert doc.set_selected_highlighter_color("#9BFF6A") is False  # no-op
    rev_before_shift = doc.revision

    # shift_all_items translates both current items AND undo/redo snapshots + bumps revision
    doc.shift_all_items(15.0, -10.0)
    assert doc.revision == rev_before_shift + 1
    assert isinstance(doc.items[0], HighlighterAnnotation)
    assert (doc.items[0].x, doc.items[0].y) == (55.0, 40.0)
    assert isinstance(doc.items[1], MosaicAnnotation)
    assert (doc.items[1].x, doc.items[1].y) == (195.0, 50.0)

    assert doc.undo() is True
    assert isinstance(doc.items[0], HighlighterAnnotation)
    assert doc.items[0].color_hex == DEFAULT_HIGHLIGHTER_COLOR_HEX
    assert (doc.items[0].x, doc.items[0].y) == (55.0, 40.0)

    rev_before_clear = doc.revision
    doc.clear()
    assert doc.revision == rev_before_clear + 1
    assert doc.items == ()
