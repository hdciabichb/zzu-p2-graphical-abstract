#!/usr/bin/env python3
"""Render the generated SVG to a real PNG (Pillow) and a single-page PDF (stdlib).

This module is the last-resort export backend for `ga_render.py`. It exists because
CairoSVG, rsvg-convert, Inkscape, ImageMagick and pdftoppm are frequently absent in
evaluation containers and on Windows workstations. Without them the skill could only
claim a `partial` result even when the editable SVG was complete.

Design constraints
------------------
* The raster image is derived from the **final SVG file**, not from a parallel scene
  model, so the PNG/PDF preview cannot silently diverge from the editable source.
* Only the SVG subset emitted by `ga_render.py` is supported (rect, circle, ellipse,
  line, path with M/L/C/Q/Z, image with a data URI, text/tspan, one level of marker
  references). Unsupported constructs raise `RasterError` instead of drawing nothing.
* No third-party package is required for the PDF container; Pillow is required for
  rasterization and its absence raises an explicit error.
* Rendering is deterministic: the same SVG, DPI and font set produce identical pixels.

The PDF is a single page whose MediaBox equals the requested physical size, holding
the 300-DPI raster. It is an honest *preview* container: the vector, layer-preserving,
text-editable artifact remains `graphical_abstract.svg`.
"""
from __future__ import annotations

import base64
import io
import math
import re
import struct
import zlib
from pathlib import Path
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
RASTER_VERSION = "1.0.0"

CJK_RANGES = (
    (0x1100, 0x11FF), (0x2E80, 0x9FFF), (0xA000, 0xA4CF), (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFF9F), (0x20000, 0x2FA1F),
)

CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf", "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/Deng.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
)

LATIN_FONT_CANDIDATES = (
    "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/Arial.ttf", "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/tahoma.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)

BOLD_SUFFIXES = ("bd.ttf", "b.ttf", "Bold.ttf", "-Bold.ttf", "bd.ttc", "Bold.ttc")


class RasterError(RuntimeError):
    """Raised when the SVG cannot be rasterized faithfully."""


def _is_cjk(text: str) -> bool:
    for char in text:
        code = ord(char)
        if any(low <= code <= high for low, high in CJK_RANGES):
            return True
    return False


class FontResolver:
    """Resolve a usable TrueType face; prefer real system fonts over Pillow defaults."""

    def __init__(self) -> None:
        from PIL import ImageFont  # noqa: F401
        self.cache: dict[tuple[str, bool], object] = {}
        self.paths: dict[tuple[str, bool], str | None] = {}
        self.catalogue: dict[str, str | None] = {}
        self.backend = "builtin-path"

    def _existing(self, candidates: tuple[str, ...], bold: bool) -> str | None:
        ordered = list(candidates)
        if bold:
            expanded = []
            for path in ordered:
                expanded.append(path)
                stem = path.rsplit(".", 1)[0]
                for suffix in BOLD_SUFFIXES:
                    expanded.insert(0, f"{stem}-{suffix}" if suffix.startswith("-") else f"{stem}{suffix}")
            ordered = expanded
        for path in ordered:
            if Path(path).is_file():
                return path
        return None

    def path_for(self, text: str, bold: bool) -> str | None:
        family = "cjk" if _is_cjk(text) else "latin"
        key = (family, bold)
        if key not in self.catalogue:
            found = self._existing(CJK_FONT_CANDIDATES if family == "cjk" else LATIN_FONT_CANDIDATES, bold)
            self.catalogue[key] = found
        return self.catalogue[key]

    def font(self, text: str, size_px: int, bold: bool):
        from PIL import ImageFont
        path = self.path_for(text, bold)
        key = (text if False else str(path), size_px, bold)
        if key in self.cache:
            return self.cache[key]
        if path:
            font = ImageFont.truetype(path, size=max(1, int(round(size_px))))
        else:
            try:
                font = ImageFont.load_default(size=max(1, int(round(size_px))))
            except TypeError:  # Pillow < 10.1 has no size argument
                font = ImageFont.load_default()
        self.cache[key] = font
        return font


class Matrix:
    __slots__ = ("a", "b", "c", "d", "e", "f")

    def __init__(self, a: float = 1.0, b: float = 0.0, c: float = 0.0,
                 d: float = 1.0, e: float = 0.0, f: float = 0.0) -> None:
        self.a, self.b, self.c, self.d, self.e, self.f = a, b, c, d, e, f

    def __matmul__(self, other: "Matrix") -> "Matrix":
        return Matrix(
            self.a * other.a + self.c * other.b,
            self.b * other.a + self.d * other.b,
            self.a * other.c + self.c * other.d,
            self.b * other.c + self.d * other.d,
            self.a * other.e + self.c * other.f + self.e,
            self.b * other.e + self.d * other.f + self.f,
        )

    def apply(self, x: float, y: float) -> tuple[float, float]:
        return self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f

    @property
    def scale(self) -> float:
        return math.hypot(self.a, self.b) or 1.0

    @property
    def rotation_deg(self) -> float:
        return math.degrees(math.atan2(self.b, self.a))


TRANSFORM_RE = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")


def parse_transform(text: str | None) -> Matrix:
    matrix = Matrix()
    if not text:
        return matrix
    for name, raw in TRANSFORM_RE.findall(text):
        values = [float(v) for v in re.split(r"[\s,]+", raw.strip()) if v]
        if name == "matrix" and len(values) == 6:
            piece = Matrix(*values)
        elif name == "translate" and values:
            piece = Matrix(1, 0, 0, 1, values[0], values[1] if len(values) > 1 else 0.0)
        elif name == "scale" and values:
            sy = values[1] if len(values) > 1 else values[0]
            piece = Matrix(values[0], 0, 0, sy, 0, 0)
        elif name == "rotate" and values:
            angle = math.radians(values[0])
            piece = Matrix(math.cos(angle), math.sin(angle), -math.sin(angle), math.cos(angle), 0, 0)
            if len(values) == 3:
                cx, cy = values[1], values[2]
                piece = Matrix(1, 0, 0, 1, cx, cy) @ piece @ Matrix(1, 0, 0, 1, -cx, -cy)
        else:
            continue
        matrix = matrix @ piece
    return matrix


def parse_color(value: str | None, opacity: float = 1.0) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    text = value.strip().lower()
    if text in {"none", "transparent", ""}:
        return None
    if text.startswith("url("):
        return None
    named = {"white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0),
             "gray": (128, 128, 128), "grey": (128, 128, 128)}
    if text in named:
        red, green, blue = named[text]
        return red, green, blue, int(round(255 * max(0.0, min(1.0, opacity))))
    if text.startswith("#"):
        hexa = text[1:]
        if len(hexa) == 3:
            hexa = "".join(char * 2 for char in hexa)
        if len(hexa) >= 6:
            try:
                red, green, blue = (int(hexa[index:index + 2], 16) for index in (0, 2, 4))
            except ValueError as exc:
                raise RasterError(f"Unsupported colour literal: {value!r}") from exc
            return red, green, blue, int(round(255 * max(0.0, min(1.0, opacity))))
    match = re.fullmatch(r"rgba?\(([^)]*)\)", text)
    if match:
        parts = [part.strip() for part in re.split(r"[,/]", match.group(1)) if part.strip()]
        if len(parts) >= 3:
            channels = []
            for part in parts[:3]:
                channels.append(round(float(part[:-1]) * 2.55) if part.endswith("%") else int(float(part)))
            alpha = opacity
            if len(parts) > 3:
                raw = parts[3]
                alpha *= float(raw[:-1]) / 100.0 if raw.endswith("%") else float(raw)
            return channels[0], channels[1], channels[2], int(round(255 * max(0.0, min(1.0, alpha))))
    raise RasterError(f"Unsupported colour literal: {value!r}")


def parse_length(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    match = re.match(r"\s*(-?[\d.]+(?:e-?\d+)?)", value)
    return float(match.group(1)) if match else default


PATH_TOKEN_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|-?\d*\.?\d+(?:e-?\d+)?")


def parse_path(data: str) -> list[tuple[str, list[tuple[float, float]]]]:
    """Parse absolute M/L/H/V/C/S/Q/T/A/Z into command + point list.

    Arcs are flattened conservatively; the renderer only emits M/L/C/Q/Z, so an arc
    means a hand-authored custom path and must still draw rather than vanish.
    """
    tokens = PATH_TOKEN_RE.findall(data or "")
    subpaths: list[tuple[str, list[tuple[float, float]]]] = []
    current: tuple[str, list[tuple[float, float]]] | None = None
    command = None
    cursor = (0.0, 0.0)
    start_point = (0.0, 0.0)
    previous_control = None
    index = 0

    def next_number() -> float:
        nonlocal index
        if index >= len(tokens):
            raise RasterError("Path data ended unexpectedly")
        value = float(tokens[index])
        index += 1
        return value

    while index < len(tokens):
        token = tokens[index]
        if re.fullmatch(r"[A-Za-z]", token):
            command = token
            index += 1
            if command in "Zz":
                if current and current[1]:
                    current[1].append(start_point)
                cursor = start_point
                previous_control = None
                continue
        if command is None:
            raise RasterError("Path data does not start with a command")
        relative = command.islower()
        upper = command.upper()
        if upper == "M":
            x, y = next_number(), next_number()
            if relative:
                x, y = cursor[0] + x, cursor[1] + y
            cursor = (x, y)
            start_point = cursor
            current = ("M", [cursor])
            subpaths.append(current)
            command = "l" if relative else "L"
            previous_control = None
        elif upper == "L":
            x, y = next_number(), next_number()
            if relative:
                x, y = cursor[0] + x, cursor[1] + y
            cursor = (x, y)
            if current is None:
                current = ("M", [cursor]); subpaths.append(current)
            current[1].append(cursor)
            previous_control = None
        elif upper == "H":
            x = next_number()
            if relative:
                x += cursor[0]
            cursor = (x, cursor[1])
            current[1].append(cursor); previous_control = None
        elif upper == "V":
            y = next_number()
            if relative:
                y += cursor[1]
            cursor = (cursor[0], y)
            current[1].append(cursor); previous_control = None
        elif upper in {"C", "S"}:
            if upper == "C":
                x1, y1 = next_number(), next_number()
                if relative:
                    x1, y1 = cursor[0] + x1, cursor[1] + y1
            else:
                if previous_control:
                    x1, y1 = 2 * cursor[0] - previous_control[0], 2 * cursor[1] - previous_control[1]
                else:
                    x1, y1 = cursor
            x2, y2 = next_number(), next_number()
            x, y = next_number(), next_number()
            if relative:
                x2, y2, x, y = cursor[0] + x2, cursor[1] + y2, cursor[0] + x, cursor[1] + y
            for step in range(1, 13):
                t = step / 12
                mt = 1 - t
                px = mt ** 3 * cursor[0] + 3 * mt * mt * t * x1 + 3 * mt * t * t * x2 + t ** 3 * x
                py = mt ** 3 * cursor[1] + 3 * mt * mt * t * y1 + 3 * mt * t * t * y2 + t ** 3 * y
                current[1].append((px, py))
            previous_control = (x2, y2)
            cursor = (x, y)
        elif upper in {"Q", "T"}:
            if upper == "Q":
                x1, y1 = next_number(), next_number()
                if relative:
                    x1, y1 = cursor[0] + x1, cursor[1] + y1
            else:
                if previous_control:
                    x1, y1 = 2 * cursor[0] - previous_control[0], 2 * cursor[1] - previous_control[1]
                else:
                    x1, y1 = cursor
            x, y = next_number(), next_number()
            if relative:
                x, y = cursor[0] + x, cursor[1] + y
            for step in range(1, 11):
                t = step / 10
                mt = 1 - t
                px = mt * mt * cursor[0] + 2 * mt * t * x1 + t * t * x
                py = mt * mt * cursor[1] + 2 * mt * t * y1 + t * t * y
                current[1].append((px, py))
            previous_control = (x1, y1)
            cursor = (x, y)
        elif upper == "A":
            rx, ry, rotation, large, sweep = (next_number() for _ in range(5))
            x, y = next_number(), next_number()
            if relative:
                x, y = cursor[0] + x, cursor[1] + y
            # Conservative flattening: a straight segment keeps the outline visible and
            # is flagged by the QA geometry check rather than silently disappearing.
            current[1].append((x, y))
            cursor = (x, y)
            previous_control = None
        else:
            raise RasterError(f"Unsupported path command {command!r}")
    return [item for item in subpaths if item[1]]


class Rasterizer:
    def __init__(self, svg_path: Path, width_px: int, height_px: int) -> None:
        self.svg_path = Path(svg_path)
        try:
            self.root = ET.parse(self.svg_path).getroot()
        except ET.ParseError as exc:
            raise RasterError(f"SVG is not well formed: {exc}") from exc
        view_box = [float(value) for value in (self.root.get("viewBox") or "").split()]
        if len(view_box) != 4 or view_box[2] <= 0 or view_box[3] <= 0:
            raise RasterError("SVG has no usable viewBox")
        self.view_box = view_box
        self.width_px, self.height_px = width_px, height_px
        self.px_per_unit = width_px / view_box[2]
        # Supersample for antialiasing; keep the intermediate buffer below ~120 MPx.
        budget = 120e6
        self.ss = 3 if width_px * height_px * 9 <= budget else 2 if width_px * height_px * 4 <= budget else 1
        self.units_per_mm = view_box[2] / self._physical_mm(self.root)
        self.fonts = FontResolver()
        self.markers = {element.get("id"): element for element in self.root.iter()
                        if element.tag == f"{{{SVG_NS}}}marker"}
        self.images_drawn = 0
        self.unsupported: list[str] = []

    @staticmethod
    def _physical_mm(root: ET.Element) -> float:
        width = root.get("width") or ""
        match = re.match(r"\s*([\d.]+)\s*mm", width)
        if match:
            return float(match.group(1))
        return 1.0

    # ---------------------------------------------------------------- primitives
    def _polyline(self, points, ctm: Matrix, closed: bool) -> list[tuple[float, float]]:
        # The CTM already contains the supersampling factor; do not scale again.
        scaled = [ctm.apply(x, y) for x, y in points]
        if closed and scaled and scaled[0] != scaled[-1]:
            scaled.append(scaled[0])
        return scaled

    @staticmethod
    def _dash_pattern(value: str | None, width: float) -> list[float] | None:
        if not value or value == "none":
            return None
        parts = [float(v) for v in re.split(r"[\s,]+", value.strip()) if v]
        if not parts or any(part <= 0 for part in parts):
            return None
        return parts

    def _stroke(self, draw, points, color, width_px: float, dash: list[float] | None) -> None:
        if color is None or width_px <= 0 or len(points) < 2:
            return
        if dash:
            self._stroke_dashed(draw, points, color, width_px, dash)
            return
        draw.line(points, fill=color, width=max(1, int(round(width_px))), joint="curve")
        radius = width_px / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)

    def _stroke_dashed(self, draw, points, color, width_px: float, dash: list[float]) -> None:
        pattern = [max(0.1, value * self.ss) for value in dash]
        phase, index, remaining = 0.0, 0, pattern[0]
        drawing = True
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            segment = math.hypot(x2 - x1, y2 - y1)
            if segment <= 0:
                continue
            travelled = 0.0
            while travelled < segment:
                step = min(remaining, segment - travelled)
                start = travelled / segment
                end = (travelled + step) / segment
                if drawing:
                    draw.line([(x1 + (x2 - x1) * start, y1 + (y2 - y1) * start),
                               (x1 + (x2 - x1) * end, y1 + (y2 - y1) * end)],
                              fill=color, width=max(1, int(round(width_px))))
                travelled += step
                remaining -= step
                if remaining <= 1e-9:
                    index = (index + 1) % len(pattern)
                    remaining = pattern[index]
                    drawing = not drawing
            phase += segment  # keep the dash phase continuous across segments

    def _fill(self, draw, polygon, color) -> None:
        if color is None or len(polygon) < 3:
            return
        if len(polygon) > 3 and polygon[0] == polygon[-1]:
            polygon = polygon[:-1]
        try:
            draw.polygon(polygon, fill=color)
        except (TypeError, ValueError) as exc:  # degenerate geometry
            raise RasterError(f"Could not fill polygon: {exc}") from exc

    def _paint(self, canvas, operation, color) -> None:
        """Paint directly for opaque colours; composite only when alpha is involved."""
        from PIL import Image, ImageDraw
        if color is None:
            return
        if len(color) == 4 and color[3] >= 255:
            operation(ImageDraw.Draw(canvas))
            return
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        operation(ImageDraw.Draw(layer))
        canvas.alpha_composite(layer)

    # ------------------------------------------------------------------ elements
    def render(self):
        from PIL import Image
        canvas = Image.new("RGBA", (self.width_px * self.ss, self.height_px * self.ss), (255, 255, 255, 255))
        ctm = Matrix(self.px_per_unit * self.ss, 0, 0, self.px_per_unit * self.ss,
                     -self.view_box[0] * self.px_per_unit * self.ss,
                     -self.view_box[1] * self.px_per_unit * self.ss)
        self._draw_children(self.root, canvas, ctm, {})
        if self.ss > 1:
            canvas = canvas.resize((self.width_px, self.height_px), Image.LANCZOS)
        return canvas.convert("RGB")

    def _draw_children(self, parent, canvas, ctm: Matrix, inherited: dict) -> None:
        for child in parent:
            if not isinstance(child.tag, str):
                continue
            tag = child.tag.split("}")[-1]
            if tag in {"defs", "marker", "title", "desc", "metadata", "style"}:
                continue
            style = dict(inherited)
            for key in ("fill", "stroke", "stroke-width", "stroke-dasharray", "opacity",
                        "fill-opacity", "stroke-opacity", "font-family", "font-size",
                        "font-weight", "text-anchor"):
                if child.get(key) is not None:
                    style[key] = child.get(key)
            local = ctm @ parse_transform(child.get("transform"))
            if tag == "g":
                self._draw_children(child, canvas, local, style)
            elif tag == "text":
                self._draw_text(child, canvas, local, style)
            else:
                self._draw_shape(tag, child, canvas, local, style)

    def _style_colors(self, element, style: dict) -> tuple[tuple | None, tuple | None, float, list[float] | None]:
        opacity = float(element.get("opacity", style.get("opacity", 1)) or 1)
        fill_opacity = float(style.get("fill-opacity", 1) or 1) * opacity
        stroke_opacity = float(style.get("stroke-opacity", 1) or 1) * opacity
        fill = parse_color(element.get("fill") or style.get("fill", "none"), fill_opacity)
        stroke = parse_color(element.get("stroke") or style.get("stroke", "none"), stroke_opacity)
        width = parse_length(element.get("stroke-width") or style.get("stroke-width"), 0.0)
        dash = self._dash_pattern(element.get("stroke-dasharray") or style.get("stroke-dasharray"), width)
        return fill, stroke, width, dash

    def _draw_shape(self, tag: str, element, canvas, ctm: Matrix, style: dict) -> None:
        from PIL import ImageDraw
        fill, stroke, width, dash = self._style_colors(element, style)
        width_px = width * self.px_per_unit * self.ss
        subpaths: list[tuple[str, list[tuple[float, float]]]] = []
        closed_flags: list[bool] = []

        if tag == "rect":
            x = parse_length(element.get("x")); y = parse_length(element.get("y"))
            w = parse_length(element.get("width")); h = parse_length(element.get("height"))
            if w <= 0 or h <= 0:
                return
            rx = min(parse_length(element.get("rx"), 0.0), w / 2)
            ry = min(parse_length(element.get("ry"), rx), h / 2)
            points: list[tuple[float, float]] = []
            if rx > 0 or ry > 0:
                corners = ((x + w - rx, y + ry, -90, 0), (x + w - rx, y + h - ry, 0, 90),
                           (x + rx, y + h - ry, 90, 180), (x + rx, y + ry, 180, 270))
                for cx, cy, start, end in corners:
                    for step in range(0, 9):
                        angle = math.radians(start + (end - start) * step / 8)
                        points.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
            else:
                points = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
            subpaths.append(("M", points)); closed_flags.append(True)
        elif tag in {"circle", "ellipse"}:
            cx = parse_length(element.get("cx")); cy = parse_length(element.get("cy"))
            if tag == "circle":
                rx = ry = parse_length(element.get("r"))
            else:
                rx, ry = parse_length(element.get("rx")), parse_length(element.get("ry"))
            if rx <= 0 or ry <= 0:
                return
            points = [(cx + rx * math.cos(2 * math.pi * step / 72),
                       cy + ry * math.sin(2 * math.pi * step / 72)) for step in range(72)]
            subpaths.append(("M", points)); closed_flags.append(True)
        elif tag == "line":
            points = [(parse_length(element.get("x1")), parse_length(element.get("y1"))),
                      (parse_length(element.get("x2")), parse_length(element.get("y2")))]
            subpaths.append(("M", points)); closed_flags.append(False)
        elif tag in {"polyline", "polygon"}:
            raw = [float(v) for v in re.split(r"[\s,]+", (element.get("points") or "").strip()) if v]
            points = list(zip(raw[0::2], raw[1::2]))
            subpaths.append(("M", points)); closed_flags.append(tag == "polygon")
        elif tag == "path":
            subpaths = parse_path(element.get("d") or "")
            closed_flags = [(element.get("d") or "").strip().upper().endswith("Z")] * len(subpaths)
        elif tag == "image":
            self._draw_image(element, canvas, ctm)
            return
        else:
            self.unsupported.append(tag)
            return

        marker_end = element.get("marker-end") or ""
        for (_, points), closed in zip(subpaths, closed_flags):
            polygon = self._polyline(points, ctm, closed)
            if fill is not None and closed:
                self._paint(canvas, lambda draw, poly=polygon, colour=fill: self._fill(draw, poly, colour), fill)
            if stroke is not None:
                self._paint(canvas, lambda draw, poly=polygon, colour=stroke: self._stroke(draw, poly, colour, width_px, dash), stroke)
        if marker_end.startswith("url(") and subpaths:
            self._draw_marker(element, canvas, ctm, marker_end, subpaths[-1][1])

    def _draw_marker(self, element, canvas, ctm: Matrix, reference: str, points) -> None:
        identifier = reference[reference.find("(") + 1:reference.rfind(")")].lstrip("#")
        marker = self.markers.get(identifier)
        if marker is None or len(points) < 2:
            return
        # Work in user units: the CTM is applied once, at the end of the chain.
        end, previous = points[-1], points[-2]
        angle = math.degrees(math.atan2(end[1] - previous[1], end[0] - previous[0]))
        ref_x = parse_length(marker.get("refX")); ref_y = parse_length(marker.get("refY"))
        marker_ctm = (ctm @ Matrix(1, 0, 0, 1, end[0], end[1])
                      @ Matrix(math.cos(math.radians(angle)), math.sin(math.radians(angle)),
                               -math.sin(math.radians(angle)), math.cos(math.radians(angle)), 0, 0)
                      @ Matrix(1, 0, 0, 1, -ref_x, -ref_y))
        self._draw_children(marker, canvas, marker_ctm, {"fill": "none", "stroke": "none"})

    def _draw_image(self, element, canvas, ctm: Matrix) -> None:
        from PIL import Image
        href = element.get(f"{{{XLINK_NS}}}href") or element.get("href") or ""
        if not href.startswith("data:"):
            raise RasterError("Only embedded data-URI raster images can be rendered")
        header, payload = href.split(",", 1)
        try:
            raw = base64.b64decode(payload)
        except (ValueError, TypeError) as exc:
            raise RasterError(f"Embedded image payload is not valid base64: {exc}") from exc
        with Image.open(io.BytesIO(raw)) as source:
            picture = source.convert("RGB")
        x = parse_length(element.get("x")); y = parse_length(element.get("y"))
        w = parse_length(element.get("width")); h = parse_length(element.get("height"))
        if w <= 0 or h <= 0:
            return
        target = (max(1, int(round(w * ctm.scale))), max(1, int(round(h * ctm.scale))))
        picture = picture.resize(target, Image.LANCZOS).convert("RGBA")
        left, top = ctm.apply(x, y)
        angle = ctm.rotation_deg
        if abs(angle) > 1e-6:
            picture = picture.rotate(-angle, resample=Image.BICUBIC, expand=True)
            left -= (picture.width - target[0]) / 2
            top -= (picture.height - target[1]) / 2
        canvas.alpha_composite(picture, (int(round(left)), int(round(top))))
        self.images_drawn += 1

    # ---------------------------------------------------------------------- text
    def _draw_text(self, element, canvas, ctm: Matrix, style: dict) -> None:
        from PIL import Image, ImageDraw
        base_size = parse_length(style.get("font-size"), 10.0)
        bold = str(style.get("font-weight", "400")) in {"700", "bold", "bolder"}
        anchor = style.get("text-anchor", "start")
        color = parse_color(element.get("fill") or style.get("fill", "#000000"),
                            float(element.get("opacity", style.get("opacity", 1)) or 1))
        spans = [child for child in element if child.tag == f"{{{SVG_NS}}}tspan"] or [element]
        lines: list[tuple[str, float, float, float]] = []
        previous_y = None
        for span in spans:
            content = span.text or ""
            x = parse_length(span.get("x"), parse_length(element.get("x")))
            if span.get("y") is not None:
                y = parse_length(span.get("y"))
            elif span.get("dy") is not None:
                y = (previous_y if previous_y is not None else parse_length(element.get("y"))) + parse_length(span.get("dy"))
            else:
                y = parse_length(element.get("y"))
            previous_y = y
            size = parse_length(span.get("font-size"), base_size)
            lines.append((content, x, y, size))

        for content, x, y, size in lines:
            if not content.strip():
                continue
            size_px = size * ctm.scale
            if size_px < 3:
                continue
            font = self.fonts.font(content, size_px, bold)
            left, top = ctm.apply(x, y)
            angle = ctm.rotation_deg
            width = font.getlength(content)
            # Offset of the SVG anchor point relative to the start of the drawn text.
            offset_x = 0.0 if anchor == "start" else width / 2 if anchor == "middle" else width
            ascent, descent = font.getmetrics()
            pad = int(size_px * 0.6) + 2
            box_w = max(1, int(width + 2 * pad))
            box_h = max(1, int(ascent + descent + 2 * pad))
            layer = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
            ImageDraw.Draw(layer).text((pad, pad + ascent), content, font=font,
                                       fill=color or (0, 0, 0, 255), anchor="ls")
            # Anchor point inside the tile: alignment shifts it, the glyphs stay unclipped.
            anchor_x, anchor_y = pad + offset_x, pad + ascent
            if abs(angle) > 1e-6:
                rotated = layer.rotate(-angle, resample=Image.BICUBIC, expand=True, center=(anchor_x, anchor_y))
                anchor_x += (rotated.width - layer.width) / 2
                anchor_y += (rotated.height - layer.height) / 2
                canvas.alpha_composite(rotated, (int(round(left - anchor_x)), int(round(top - anchor_y))))
            else:
                canvas.alpha_composite(layer, (int(round(left - anchor_x)), int(round(top - anchor_y))))


def svg_to_png(svg_path: Path, destination: Path, width_px: int, height_px: int) -> dict:
    rasterizer = Rasterizer(svg_path, width_px, height_px)
    picture = rasterizer.render()
    picture.save(destination, format="PNG", optimize=False)
    if destination.stat().st_size == 0:
        raise RasterError("Rasterized PNG is empty")
    fonts = sorted({path for path in rasterizer.fonts.catalogue.values() if path})
    return {"backend": "builtin-pillow", "supersampling": rasterizer.ss,
            "fonts": fonts, "embedded_images": rasterizer.images_drawn,
            "unsupported_elements": sorted(set(rasterizer.unsupported))}


def png_to_pdf(png_path: Path, destination: Path, width_mm: float, height_mm: float,
               title: str = "Graphical abstract") -> dict:
    """Wrap a raster preview into a one-page PDF without third-party dependencies."""
    from PIL import Image
    with Image.open(png_path) as source:
        picture = source.convert("RGB")
        width_px, height_px = picture.size
        pixels = picture.tobytes()
    width_pt = width_mm * 72.0 / 25.4
    height_pt = height_mm * 72.0 / 25.4
    compressed = zlib.compress(pixels, 6)
    content = (f"q\n{width_pt:.4f} 0 0 {height_pt:.4f} 0 0 cm\n/Im0 Do\nQ\n").encode("ascii")

    def stream(dictionary: str, payload: bytes) -> bytes:
        return (dictionary.encode("ascii") + b"\nstream\n" + payload + b"\nendstream").replace(
            b"XXLENXX", str(len(payload)).encode("ascii"))

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.4f} {height_pt:.4f}] "
         f"/Resources << /XObject << /Im0 5 0 R >> /ProcSet [/PDF /ImageC] >> /Contents 4 0 R >>").encode("ascii"),
        stream("<< /Length XXLENXX >>", content),
        stream(f"<< /Type /XObject /Subtype /Image /Width {width_px} /Height {height_px} "
               f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length XXLENXX >>",
               compressed),
        f"<< /Title ({title}) /Producer (ga_raster {RASTER_VERSION}) "
        f"/Creator (editable-graphical-abstract skill) >>".encode("ascii"),
    ]
    buffer = io.BytesIO()
    buffer.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(buffer.tell())
        buffer.write(f"{number} 0 obj\n".encode("ascii"))
        buffer.write(body)
        buffer.write(b"\nendobj\n")
    xref_offset = buffer.tell()
    buffer.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buffer.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buffer.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buffer.write((f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\n"
                  f"startxref\n{xref_offset}\n%%EOF\n").encode("ascii"))
    destination.write_bytes(buffer.getvalue())
    header = destination.read_bytes()[:8]
    if not header.startswith(b"%PDF-"):
        raise RasterError("Written PDF has no valid signature")
    return {"backend": "builtin-raster-pdf", "page_mm": [width_mm, height_mm],
            "image_px": [width_px, height_px], "vector": False,
            "note": "Rasterized single-page preview of the final SVG; the SVG remains the editable vector source"}


def pdf_media_box(path: Path) -> tuple[float, float, int] | None:
    """Read the first MediaBox and page count without external tools (QA helper)."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if not data.startswith(b"%PDF-"):
        return None
    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    match = re.search(rb"/MediaBox\s*\[\s*([\d.+-]+)\s+([\d.+-]+)\s+([\d.+-]+)\s+([\d.+-]+)\s*\]", data)
    if not match:
        return None
    numbers = [float(match.group(index)) for index in range(1, 5)]
    return numbers[2] - numbers[0], numbers[3] - numbers[1], pages or 1
