"""Non-destructive vector annotation document with immutable Undo/Redo history."""

from __future__ import annotations

from dataclasses import replace

from quickcap.annotations.geometry import HIT_TOLERANCE_PX, hit_test_item, translate_item
from quickcap.annotations.models import (
    AnnotationItem,
    ArrowAnnotation,
    EllipseAnnotation,
    HighlighterAnnotation,
    MOSAIC_BLOCK_SIZE_MAX,
    MOSAIC_BLOCK_SIZE_MIN,
    MosaicAnnotation,
    RectAnnotation,
    TextAnnotation,
)


class AnnotationDocument:
    """Owns the vector annotation stack, active selection, and synchronized Undo/Redo history."""

    def __init__(self, max_history: int = 100) -> None:
        self._items: list[AnnotationItem] = []
        self._selected_id: str | None = None
        self._undo_stack: list[tuple[AnnotationItem, ...]] = []
        self._redo_stack: list[tuple[AnnotationItem, ...]] = []
        self._max_history = max(1, max_history)
        self._in_transaction: bool = False
        self._transaction_snapshot: tuple[AnnotationItem, ...] | None = None
        self._revision: int = 0

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def items(self) -> tuple[AnnotationItem, ...]:
        return tuple(self._items)

    @property
    def selected_id(self) -> str | None:
        return self._selected_id

    @property
    def selected_item(self) -> AnnotationItem | None:
        if self._selected_id is None:
            return None
        for item in self._items:
            if item.id == self._selected_id:
                return item
        return None

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    def _push_undo_snapshot(self, snapshot: tuple[AnnotationItem, ...]) -> None:
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > self._max_history:
            del self._undo_stack[0 : len(self._undo_stack) - self._max_history]
        self._redo_stack.clear()

    def select(self, item_id: str | None) -> None:
        if item_id is None:
            self._selected_id = None
            return
        if any(item.id == item_id for item in self._items):
            self._selected_id = item_id
        else:
            self._selected_id = None

    def get_item(self, item_id: str) -> AnnotationItem | None:
        for item in self._items:
            if item.id == item_id:
                return item
        return None

    def index_of(self, item_id: str) -> int:
        for idx, item in enumerate(self._items):
            if item.id == item_id:
                return idx
        return -1

    def add_item(self, item: AnnotationItem) -> None:
        self._push_undo_snapshot(tuple(self._items))
        self._items.append(item)
        self._selected_id = item.id
        self._revision += 1

    def update_item(self, item: AnnotationItem, record_undo: bool = True) -> None:
        for idx, existing in enumerate(self._items):
            if existing.id == item.id:
                if existing == item:
                    return
                if record_undo and not self._in_transaction:
                    self._push_undo_snapshot(tuple(self._items))
                self._items[idx] = item
                self._revision += 1
                return

    def begin_transaction(self) -> None:
        """Capture a single undo checkpoint before an interactive drag/resize sequence."""
        if not self._in_transaction:
            self._in_transaction = True
            self._transaction_snapshot = tuple(self._items)

    def commit_transaction(self) -> None:
        """Commit the interactive transaction as a single Undo step if anything changed."""
        if not self._in_transaction:
            return
        snapshot = self._transaction_snapshot
        self._in_transaction = False
        self._transaction_snapshot = None
        if snapshot is not None and snapshot != tuple(self._items):
            self._push_undo_snapshot(snapshot)

    def delete_selected(self) -> bool:
        if self._selected_id is None:
            return False
        for idx, item in enumerate(self._items):
            if item.id == self._selected_id:
                self._push_undo_snapshot(tuple(self._items))
                del self._items[idx]
                self._selected_id = None
                self._revision += 1
                return True
        self._selected_id = None
        return False

    def select_at(self, px: float, py: float, tolerance: float = HIT_TOLERANCE_PX) -> str | None:
        """Hit-test from topmost annotation down to bottommost and update selection."""
        for item in reversed(self._items):
            if hit_test_item(item, px, py, tolerance=tolerance):
                self._selected_id = item.id
                return item.id
        self._selected_id = None
        return None

    def set_selected_style(
        self,
        color_hex: str | None = None,
        stroke_width: int | None = None,
        font_size: int | None = None,
    ) -> bool:
        """Update style properties of the selected styled annotation item."""
        target = self.selected_item
        if not isinstance(
            target, (RectAnnotation, EllipseAnnotation, ArrowAnnotation, TextAnnotation)
        ):
            return False
        new_style = replace(
            target.style,
            color_hex=color_hex if color_hex is not None else target.style.color_hex,
            stroke_width=stroke_width if stroke_width is not None else target.style.stroke_width,
            font_size=font_size if font_size is not None else target.style.font_size,
        )
        if new_style == target.style:
            return False
        self.update_item(replace(target, style=new_style), record_undo=True)
        return True

    def set_selected_highlighter_color(self, color_hex: str) -> bool:
        """Update color_hex of the currently selected HighlighterAnnotation."""
        target = self.selected_item
        if not isinstance(target, HighlighterAnnotation):
            return False
        normalized_hex = color_hex.upper()
        if target.color_hex.upper() == normalized_hex:
            return False
        self.update_item(replace(target, color_hex=normalized_hex), record_undo=True)
        return True

    def set_selected_mosaic_block_size(self, block_size: int) -> bool:
        """Update block_size of the currently selected MosaicAnnotation."""
        target = self.selected_item
        if not isinstance(target, MosaicAnnotation):
            return False
        clamped = max(MOSAIC_BLOCK_SIZE_MIN, min(int(block_size), MOSAIC_BLOCK_SIZE_MAX))
        if target.block_size == clamped:
            return False
        self.update_item(replace(target, block_size=clamped), record_undo=True)
        return True

    def shift_all_items(self, dx: float, dy: float) -> None:
        """Translate current items AND every Undo/Redo snapshot synchronously without adding history.

        Used when resizing the left or top edge of the capture selection so previously
        recorded Undo/Redo states stay aligned to the shifted capture origin.
        """
        if dx == 0.0 and dy == 0.0:
            return
        self._items = [translate_item(item, dx, dy) for item in self._items]
        self._undo_stack = [
            tuple(translate_item(item, dx, dy) for item in snap) for snap in self._undo_stack
        ]
        self._redo_stack = [
            tuple(translate_item(item, dx, dy) for item in snap) for snap in self._redo_stack
        ]
        if self._transaction_snapshot is not None:
            self._transaction_snapshot = tuple(
                translate_item(item, dx, dy) for item in self._transaction_snapshot
            )
        self._revision += 1

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(tuple(self._items))
        previous = self._undo_stack.pop()
        self._items = list(previous)
        if self._selected_id is not None and not any(
            item.id == self._selected_id for item in self._items
        ):
            self._selected_id = None
        self._revision += 1
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(tuple(self._items))
        nxt = self._redo_stack.pop()
        self._items = list(nxt)
        if self._selected_id is not None and not any(
            item.id == self._selected_id for item in self._items
        ):
            self._selected_id = None
        self._revision += 1
        return True

    def clear(self) -> None:
        self._items.clear()
        self._selected_id = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._in_transaction = False
        self._transaction_snapshot = None
        self._revision += 1
