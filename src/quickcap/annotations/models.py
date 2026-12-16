"""Vector annotation data models and style presets."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Union
import uuid


class AnnotationTool(Enum):
    SELECT = "select"
    RECT = "rect"
    ELLIPSE = "ellipse"
    ARROW = "arrow"
    TEXT = "text"
    HIGHLIGHTER = "highlighter"
    MOSAIC = "mosaic"


class HandleKind(Enum):
    NONE = "none"
    MOVE = "move"
    TOP_LEFT = "top_left"
    TOP = "top"
    TOP_RIGHT = "top_right"
    RIGHT = "right"
    BOTTOM_RIGHT = "bottom_right"
    BOTTOM = "bottom"
    BOTTOM_LEFT = "bottom_left"
    LEFT = "left"
    ARROW_START = "arrow_start"
    ARROW_END = "arrow_end"


DEFAULT_PALETTE_HEX: tuple[str, ...] = (
    "#FF3B30",
    "#FFCC00",
    "#34C759",
    "#007AFF",
    "#FFFFFF",
    "#1C1C1E",
)
STROKE_WIDTH_PRESETS: tuple[int, ...] = (2, 4, 6, 8)
FONT_SIZE_PRESETS: tuple[int, ...] = (14, 18, 24, 32)

HIGHLIGHTER_PALETTE_HEX: tuple[str, ...] = (
    "#FFF100",
    "#9BFF6A",
    "#7CE8FF",
    "#FF9CE6",
    "#FFC266",
)
DEFAULT_HIGHLIGHTER_COLOR_HEX: str = "#FFF100"

MOSAIC_BLOCK_SIZE_PRESETS: tuple[int, ...] = (8, 12, 18)
DEFAULT_MOSAIC_BLOCK_SIZE: int = 12
MOSAIC_BLOCK_SIZE_MIN: int = 4
MOSAIC_BLOCK_SIZE_MAX: int = 48


def create_annotation_id() -> str:
    """Generate a compact 12-character UUID4 hex identifier."""
    return uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class AnnotationStyle:
    color_hex: str = "#FF3B30"
    stroke_width: int = 4
    font_size: int = 18
    font_family: str = "Segoe UI"


@dataclass(frozen=True)
class RectAnnotation:
    id: str
    style: AnnotationStyle
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class EllipseAnnotation:
    id: str
    style: AnnotationStyle
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class ArrowAnnotation:
    id: str
    style: AnnotationStyle
    start_x: float
    start_y: float
    end_x: float
    end_y: float


@dataclass(frozen=True)
class TextAnnotation:
    id: str
    style: AnnotationStyle
    x: float
    y: float
    width: float
    height: float
    text: str


@dataclass(frozen=True)
class HighlighterAnnotation:
    id: str
    color_hex: str
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class MosaicAnnotation:
    id: str
    block_size: int
    x: float
    y: float
    width: float
    height: float


StyledAnnotationItem = Union[
    RectAnnotation,
    EllipseAnnotation,
    ArrowAnnotation,
    TextAnnotation,
]

AnnotationItem = Union[
    RectAnnotation,
    EllipseAnnotation,
    ArrowAnnotation,
    TextAnnotation,
    HighlighterAnnotation,
    MosaicAnnotation,
]
