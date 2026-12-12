#!/usr/bin/env python3
"""Render an evidence-linked JSON specification as layered editable SVG.

Python standard library is sufficient for SVG output. PNG/PDF export uses an
available local backend and records the backend actually used. No network calls.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import importlib.metadata
import json
import math
import mimetypes
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

RENDERER_VERSION = "1.1.0"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
RELATIONS = {
    "sequence", "causes", "activates", "inhibits", "transports",
    "associates", "measures", "contains", "labels",
}
TEXT_ROLES = {"question", "method", "result", "conclusion"}
ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)
ET.register_namespace("inkscape", INKSCAPE_NS)


class RenderError(RuntimeError):
    pass


class ExportError(RenderError):
    pass


def load_json(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise RenderError(f"Expected a JSON object: {path}")
    return value


def atomic_write_text(path: str | Path, text: str) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=destination.name + ".", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_resource(path_text: str, spec_path: str | Path, source_root: str | Path | None) -> Path:
    candidate = Path(path_text).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()
    choices = [Path(spec_path).resolve().parent / candidate]
    if source_root:
        choices.append(Path(source_root).resolve() / candidate)
    for choice in choices:
        if choice.exists():
            return choice.resolve()
    return choices[0].resolve()


def finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise RenderError(f"{label} must be a finite number")
    return float(value)


def deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def format_number(value: float, precision: int = 2) -> str:
    if value is None:
        return "Not reported"
    value = float(value)
    if value == 0:
        return "0"
    if abs(value) >= 10000 or abs(value) < 0.001:
        return f"{value:.{precision}e}"
    text = f"{value:.{precision}f}".rstrip("0").rstrip(".")
    return text if text not in {"-0", ""} else "0"


def hex_rgb(color: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"#([0-9A-Fa-f]{6})", color or "")
    if not match:
        raise RenderError(f"Expected six-digit hex color, got {color!r}")
    raw = match.group(1)
    return tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))


def mix_color(first: str, second: str, fraction: float) -> str:
    a, b = hex_rgb(first), hex_rgb(second)
    fraction = max(0.0, min(1.0, fraction))
    values = [round(a[i] * (1 - fraction) + b[i] * fraction) for i in range(3)]
    return "#" + "".join(f"{v:02X}" for v in values)


def sample_scale(colors: list[str], fraction: float) -> str:
    if len(colors) < 2:
        raise RenderError("A color scale needs at least two colors")
    position = max(0.0, min(1.0, fraction)) * (len(colors) - 1)
    left = min(int(position), len(colors) - 2)
    return mix_color(colors[left], colors[left + 1], position - left)


class FontMetrics:
    """Best-effort local font metrics; records whether real font metrics were used."""

    def __init__(self, family: str):
        self.family = family
        self.font_paths: dict[bool, str | None] = {False: None, True: None}
        self.fonts: dict[tuple[bool, int], object] = {}
        self.backend = "character-estimate"
        try:
            from PIL import ImageFont  # noqa: F401
            self.pil_available = True
        except ImportError:
            self.pil_available = False
        if self.pil_available and shutil.which("fc-match"):
            primary = family.split(",")[0].strip()
            for bold in (False, True):
                pattern = primary + (":style=Bold" if bold else ":style=Regular")
                try:
                    result = subprocess.run(
                        ["fc-match", "-f", "%{file}", pattern],
                        check=True, capture_output=True, text=True, timeout=10, errors="replace",
                    )
                    candidate = result.stdout.strip().splitlines()[0]
                    if candidate and Path(candidate).is_file():
                        self.font_paths[bold] = candidate
                except (OSError, subprocess.SubprocessError, IndexError):
                    pass
            if self.font_paths[False]:
                self.backend = "Pillow+fontconfig"
        if self.pil_available and not self.font_paths[False]:
            # Windows/macOS and minimal Linux images often ship no fontconfig.
            # Resolve the same faces the raster backend uses so measured widths and
            # rendered glyphs agree instead of silently diverging.
            try:
                import ga_raster
                resolver = ga_raster.FontResolver()
                self.font_paths[False] = resolver.path_for("Aa", False)
                self.font_paths[True] = resolver.path_for("Aa", True) or self.font_paths[False]
            except Exception:
                pass
            if self.font_paths[False]:
                self.backend = "Pillow+system-font"

    def _font(self, size: int, bold: bool):
        from PIL import ImageFont
        key = (bold, size)
        if key not in self.fonts:
            path = self.font_paths[bold] or self.font_paths[False]
            if not path:
                raise RenderError("No measurable local font was resolved")
            self.fonts[key] = ImageFont.truetype(path, size=size)
        return self.fonts[key]

    def width(self, text: str, size_pt: float, bold: bool = False) -> float:
        if not text:
            return 0.0
        if self.pil_available and (self.font_paths[False] or self.font_paths[True]):
            try:
                width_at_100 = self._font(100, bold).getlength(text)
                return width_at_100 / 100.0 * size_pt * 25.4 / 72.0
            except Exception:
                pass
        units = 0.0
        for char in text:
            if char == "\t":
                units += 2.0
            elif unicodedata.east_asian_width(char) in {"W", "F"}:
                units += 1.0
            elif char.isspace():
                units += 0.28
            elif char in "ilI.,:;!|'`":
                units += 0.28
            elif char in "MW@#%":
                units += 0.85
            else:
                units += 0.53
        return units * size_pt * 25.4 / 72.0

    def _split_long_token(self, token: str, width_mm: float, size_pt: float, bold: bool) -> list[str]:
        pieces, current = [], ""
        for char in token:
            trial = current + char
            if current and self.width(trial, size_pt, bold) > width_mm:
                pieces.append(current)
                current = char
            else:
                current = trial
        if current:
            pieces.append(current)
        return pieces

    def wrap(self, text: str, width_mm: float, size_pt: float, bold: bool = False) -> list[str]:
        if width_mm <= 0:
            raise RenderError("Text wrapping width must be positive")
        output: list[str] = []
        for paragraph in str(text).split("\n"):
            if paragraph == "":
                output.append("")
                continue
            tokens = re.findall(r"\S+\s*|\s+", paragraph)
            line = ""
            for token in tokens:
                if self.width(token.strip(), size_pt, bold) > width_mm:
                    if line.strip():
                        output.append(line.strip())
                        line = ""
                    stripped = token.strip()
                    # Keep scientific words intact. An over-wide Latin token
                    # makes layout() reduce font size or report overflow instead
                    # of producing misleading mid-word line breaks. CJK and
                    # other non-Latin strings may still break by character.
                    if re.search(r"[A-Za-z]", stripped):
                        line = stripped
                    else:
                        output.extend(self._split_long_token(stripped, width_mm, size_pt, bold))
                    continue
                trial = line + token
                if line.strip() and self.width(trial.strip(), size_pt, bold) > width_mm:
                    output.append(line.strip())
                    line = token.lstrip()
                else:
                    line = trial
            if line.strip():
                output.append(line.strip())
        return output or [""]

    def _hard_wrap(self, text: str, width_mm: float, size_pt: float, bold: bool) -> list[str]:
        """Last-resort wrapping that breaks inside a Latin token instead of failing."""
        output: list[str] = []
        for paragraph in str(text).split("\n"):
            if paragraph == "":
                output.append("")
                continue
            current = ""
            for token in re.findall(r"\S+\s*|\s+", paragraph):
                for piece in ([token] if self.width(token.strip(), size_pt, bold) <= width_mm
                              else self._split_long_token(token.strip() or token, width_mm, size_pt, bold)):
                    if current and self.width((current + piece).strip(), size_pt, bold) > width_mm:
                        output.append(current.strip()); current = piece
                    else:
                        current += piece
            if current.strip():
                output.append(current.strip())
        return output or [""]

    @staticmethod
    def _measure(lines: list[str], size: float, line_height: float) -> tuple[float, float]:
        line_mm = size * 25.4 / 72.0 * line_height
        return line_mm * len(lines), line_mm

    def _ellipsize(self, lines: list[str], width_mm: float, size_pt: float, bold: bool) -> tuple[list[str], int]:
        output, dropped = [], 0
        for line in lines:
            if self.width(line, size_pt, bold) <= width_mm:
                output.append(line)
                continue
            trimmed = line
            while trimmed and self.width(trimmed + "…", size_pt, bold) > width_mm:
                trimmed = trimmed[:-1]
            if not trimmed:
                dropped += 1
                trimmed = "…"
            output.append(trimmed.rstrip() + "…")
        return output, dropped

    def layout(self, text: str, width_mm: float, height_mm: float, size_pt: float,
               min_size_pt: float, line_height: float, bold: bool = False,
               policy: str = "fit") -> dict:
        """Fit text into a box.

        policy="strict" reproduces the historical behaviour (raise on overflow) and is
        used by the QA checker. policy="fit" (the renderer default) degrades in a
        recorded, deterministic order so that one tight label cannot destroy an entire
        figure: shrink to the declared minimum, tighten leading, allow hard breaks,
        shrink slightly below the minimum, and only then truncate with an ellipsis.
        Every deviation is reported in the returned ``fit`` record.
        """
        if min_size_pt > size_pt:
            raise RenderError("min_font_size_pt cannot exceed font_size_pt")
        if width_mm <= 0 or height_mm <= 0:
            if policy == "strict":
                raise RenderError(f"Text box must be positive; got {width_mm:.2f}x{height_mm:.2f} mm")
            return {"lines": [str(text)], "font_size_pt": size_pt, "line_mm": size_pt * 25.4 / 72.0 * line_height,
                    "height_mm": 0.0, "max_width_mm": 0.0,
                    "fit": {"status": "overflow", "notes": ["Text box had no positive area"], "truncated": False}}

        notes: list[str] = []
        size = size_pt
        step = 0.25
        while size >= min_size_pt - 1e-9:
            lines = self.wrap(text, width_mm, size, bold)
            total_h, line_mm = self._measure(lines, size, line_height)
            max_w = max((self.width(line, size, bold) for line in lines), default=0.0)
            if total_h <= height_mm + 1e-6 and max_w <= width_mm + 1e-6:
                status = "ok" if abs(size - size_pt) < 1e-9 else "shrunk"
                if status == "shrunk":
                    notes.append(f"font reduced {size_pt:.2f} -> {size:.2f} pt to fit the box")
                return {"lines": lines, "font_size_pt": size, "line_mm": line_mm, "height_mm": total_h,
                        "max_width_mm": max_w, "fit": {"status": status, "notes": notes, "truncated": False}}
            size = round(size - step, 4)

        if policy == "strict":
            lines = self.wrap(text, width_mm, min_size_pt, bold)
            total_h, _ = self._measure(lines, min_size_pt, line_height)
            max_w = max((self.width(line, min_size_pt, bold) for line in lines), default=0.0)
            raise RenderError(
                f"Text overflow: needs {total_h:.2f} mm height in {height_mm:.2f} mm; "
                f"widest line {max_w:.2f} mm in {width_mm:.2f} mm "
                f"at minimum {min_size_pt:.2f} pt; text={text[:100]!r}"
            )

        for tight in (line_height, min(line_height, 1.06), 1.0):
            lines = self.wrap(text, width_mm, min_size_pt, bool(bold))
            total_h, line_mm = self._measure(lines, min_size_pt, tight)
            max_w = max((self.width(line, min_size_pt, bool(bold)) for line in lines), default=0.0)
            if total_h <= height_mm + 1e-6 and max_w <= width_mm + 1e-6:
                notes.append(f"leading tightened to {tight:.2f} at {min_size_pt:.2f} pt")
                return {"lines": lines, "font_size_pt": min_size_pt, "line_mm": line_mm, "height_mm": total_h,
                        "max_width_mm": max_w,
                        "fit": {"status": "shrunk", "notes": notes, "truncated": False}}

        lines = self._hard_wrap(text, width_mm, min_size_pt, bool(bold))
        total_h, line_mm = self._measure(lines, min_size_pt, line_height)
        max_w = max((self.width(line, min_size_pt, bool(bold)) for line in lines), default=0.0)
        if total_h <= height_mm + 1e-6 and max_w <= width_mm + 1e-6:
            notes.append("a long token had to be broken inside the word")
            return {"lines": lines, "font_size_pt": min_size_pt, "line_mm": line_mm, "height_mm": total_h,
                    "max_width_mm": max_w, "fit": {"status": "hard-break", "notes": notes, "truncated": False}}

        floor = max(3.5, min_size_pt * 0.72)
        size = round(min_size_pt - step, 4)
        while size >= floor - 1e-9:
            lines = self._hard_wrap(text, width_mm, size, bool(bold))
            total_h, line_mm = self._measure(lines, size, line_height)
            max_w = max((self.width(line, size, bool(bold)) for line in lines), default=0.0)
            if total_h <= height_mm + 1e-6 and max_w <= width_mm + 1e-6:
                notes.append(f"font forced to {size:.2f} pt, below the declared minimum {min_size_pt:.2f} pt")
                return {"lines": lines, "font_size_pt": size, "line_mm": line_mm, "height_mm": total_h,
                        "max_width_mm": max_w,
                        "fit": {"status": "below-minimum", "notes": notes, "truncated": False}}
            size = round(size - step, 4)

        size = floor
        lines = self._hard_wrap(text, width_mm, size, bool(bold))
        lines, ellipsized = self._ellipsize(lines, width_mm, size, bool(bold))
        line_mm = size * 25.4 / 72.0 * line_height
        room = max(1, int((height_mm + 1e-6) // line_mm)) if line_mm else 1
        hidden_lines = 0
        if len(lines) > room:
            # Overflowing lines would run across neighbouring objects; keep only the
            # lines that fit and record exactly how much visible text was dropped.
            hidden_lines = len(lines) - room
            lines = lines[:room]
            notes.append(f"{hidden_lines} of {len(lines) + hidden_lines} lines hidden: the box cannot show the whole label")
        total_h, line_mm = self._measure(lines, size, line_height)
        max_w = max((self.width(line, size, bool(bold)) for line in lines), default=0.0)
        notes.append(f"text truncated with an ellipsis at the {floor:.2f} pt floor")
        status = "truncated"
        return {"lines": lines, "font_size_pt": size, "line_mm": line_mm, "height_mm": total_h,
                "max_width_mm": max_w,
                "fit": {"status": status, "notes": notes + ([f"{ellipsized} line(s) ellipsized"] if ellipsized else []),
                        "truncated": True}}


class SVGBuilder:
    def __init__(self, spec: dict, theme: dict):
        self.spec = spec
        self.theme = theme
        self.scale = float(theme.get("units_per_mm", 10))
        self.width_mm = finite_number(spec["canvas"]["width_mm"], "canvas.width_mm")
        self.height_mm = finite_number(spec["canvas"]["height_mm"], "canvas.height_mm")
        self.width = self.width_mm * self.scale
        self.height = self.height_mm * self.scale
        self.root = ET.Element(self.tag("svg"), {
            "version": "1.1",
            "width": f"{self.width_mm:g}mm",
            "height": f"{self.height_mm:g}mm",
            "viewBox": f"0 0 {self.width:g} {self.height:g}",
            "data-renderer": f"ga_render/{RENDERER_VERSION}",
        })
        self.defs = ET.SubElement(self.root, self.tag("defs"))
        self.layers: dict[str, ET.Element] = {}
        self.markers: set[tuple[str, str]] = set()
        self.metrics = FontMetrics(theme["font_family"])
        self.text_policy = str(theme.get("text_policy", "fit"))
        self.fit_findings: list[dict] = []
        background = spec["canvas"].get("background", theme["colors"]["background"])
        ET.SubElement(self.root, self.tag("rect"), {
            "id": "canvas-background", "x": "0", "y": "0",
            "width": self.n(self.width), "height": self.n(self.height), "fill": background,
        })
        # Pre-create core layers in back-to-front order. Creating a background
        # layer after an entity layer would otherwise hide earlier artwork.
        for layer_name in ("background", "entities", "data", "connectors", "annotations"):
            self.layer(layer_name)

    @staticmethod
    def tag(name: str) -> str:
        return f"{{{SVG_NS}}}{name}"

    @staticmethod
    def n(value: float) -> str:
        rounded = round(float(value), 3)
        return f"{rounded:.3f}".rstrip("0").rstrip(".") if rounded else "0"

    def u(self, mm: float) -> str:
        return self.n(mm * self.scale)

    def layer(self, name: str) -> ET.Element:
        if name not in self.layers:
            label = name.replace("-", " ").title()
            group = ET.SubElement(self.root, self.tag("g"), {
                "id": f"layer-{name}", f"{{{INKSCAPE_NS}}}groupmode": "layer",
                f"{{{INKSCAPE_NS}}}label": label,
            })
            self.layers[name] = group
        return self.layers[name]

    def group(self, parent: ET.Element, identifier: str, **attrs: object) -> ET.Element:
        values = {"id": identifier}
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("g"), values)

    def rect(self, parent: ET.Element, x: float, y: float, w: float, h: float,
             fill: str = "none", stroke: str = "none", stroke_mm: float = 0.0,
             radius_mm: float = 0.0, **attrs: object) -> ET.Element:
        values = {
            "x": self.u(x), "y": self.u(y), "width": self.u(w), "height": self.u(h),
            "fill": fill, "stroke": stroke,
        }
        if stroke != "none" and stroke_mm > 0:
            values["stroke-width"] = self.u(stroke_mm)
        if radius_mm:
            values["rx"] = self.u(radius_mm)
            values["ry"] = self.u(radius_mm)
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("rect"), values)

    def line(self, parent: ET.Element, x1: float, y1: float, x2: float, y2: float,
             stroke: str, stroke_mm: float = 0.35, **attrs: object) -> ET.Element:
        values = {
            "x1": self.u(x1), "y1": self.u(y1), "x2": self.u(x2), "y2": self.u(y2),
            "stroke": stroke, "stroke-width": self.u(stroke_mm), "fill": "none",
            "stroke-linecap": "round",
        }
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("line"), values)

    def circle(self, parent: ET.Element, cx: float, cy: float, radius: float,
               fill: str, stroke: str = "none", stroke_mm: float = 0.0, **attrs: object) -> ET.Element:
        values = {"cx": self.u(cx), "cy": self.u(cy), "r": self.u(radius), "fill": fill, "stroke": stroke}
        if stroke != "none" and stroke_mm:
            values["stroke-width"] = self.u(stroke_mm)
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("circle"), values)

    def ellipse(self, parent: ET.Element, cx: float, cy: float, rx: float, ry: float,
                fill: str, stroke: str = "none", stroke_mm: float = 0.0, **attrs: object) -> ET.Element:
        values = {
            "cx": self.u(cx), "cy": self.u(cy), "rx": self.u(rx), "ry": self.u(ry),
            "fill": fill, "stroke": stroke,
        }
        if stroke != "none" and stroke_mm:
            values["stroke-width"] = self.u(stroke_mm)
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("ellipse"), values)

    def path(self, parent: ET.Element, d: str, fill: str = "none", stroke: str = "none",
             stroke_mm: float = 0.0, **attrs: object) -> ET.Element:
        values = {"d": d, "fill": fill, "stroke": stroke}
        if stroke != "none" and stroke_mm:
            values["stroke-width"] = self.u(stroke_mm)
            values.setdefault("stroke-linecap", "round")
            values.setdefault("stroke-linejoin", "round")
        values.update({key.replace("_", "-"): str(value) for key, value in attrs.items() if value is not None})
        return ET.SubElement(parent, self.tag("path"), values)

    def text(self, parent: ET.Element, text: str, x: float, y: float, w: float, h: float,
             size_pt: float = 9.0, min_size_pt: float = 7.0, color: str = "#17202A",
             bold: bool = False, align: str = "left", valign: str = "top",
             line_height: float | None = None, identifier: str | None = None,
             policy: str | None = None) -> dict:
        layout = self.metrics.layout(
            text, w, h, size_pt, min_size_pt,
            line_height or float(self.theme.get("line_height", 1.22)), bold,
            policy=policy or self.text_policy,
        )
        fit = layout.get("fit") or {}
        if fit.get("status") not in {None, "ok"}:
            self.fit_findings.append({
                "object": identifier or f"text:{str(text)[:40]}",
                "status": fit.get("status"), "notes": fit.get("notes", []),
                "declared_min_pt": round(min_size_pt, 2), "used_pt": round(layout["font_size_pt"], 2),
                "box_mm": [round(w, 2), round(h, 2)], "text_preview": str(text)[:120],
            })
        anchor = {"left": "start", "center": "middle", "right": "end"}.get(align)
        if not anchor:
            raise RenderError(f"Unknown text alignment: {align}")
        text_x = x if align == "left" else x + w / 2 if align == "center" else x + w
        if valign == "top":
            first_baseline = y + layout["font_size_pt"] * 25.4 / 72.0
        elif valign == "middle":
            first_baseline = y + (h - layout["height_mm"]) / 2 + layout["font_size_pt"] * 25.4 / 72.0
        elif valign == "bottom":
            first_baseline = y + h - layout["height_mm"] + layout["font_size_pt"] * 25.4 / 72.0
        else:
            raise RenderError(f"Unknown vertical alignment: {valign}")
        attrs = {
            "x": self.u(text_x), "y": self.u(first_baseline),
            "fill": color, "font-family": self.theme["font_family"],
            "font-size": self.u(layout["font_size_pt"] * 25.4 / 72.0),
            "font-weight": "700" if bold else "400",
            "text-anchor": anchor, "xml:space": "preserve",
            "data-full-text": text,
        }
        if identifier:
            attrs["id"] = identifier
        element = ET.SubElement(parent, self.tag("text"), attrs)
        for index, line in enumerate(layout["lines"]):
            tspan = ET.SubElement(element, self.tag("tspan"), {
                "x": self.u(text_x),
                "dy": "0" if index == 0 else self.u(layout["line_mm"]),
            })
            tspan.text = line if line else " "
        return layout

    def marker(self, color: str, kind: str) -> str:
        key = (color, kind)
        identifier = f"marker-{kind}-{color[1:].lower()}"
        if key in self.markers:
            return identifier
        self.markers.add(key)
        if kind == "bar":
            marker = ET.SubElement(self.defs, self.tag("marker"), {
                "id": identifier, "markerWidth": self.u(2.5), "markerHeight": self.u(4.0),
                "refX": self.u(0.8), "refY": self.u(2.0), "orient": "auto",
                "markerUnits": "userSpaceOnUse",
            })
            self.line(marker, 0.8, 0.2, 0.8, 3.8, color, 0.55)
        else:
            marker = ET.SubElement(self.defs, self.tag("marker"), {
                "id": identifier, "markerWidth": self.u(3.4), "markerHeight": self.u(3.4),
                "refX": self.u(3.0), "refY": self.u(1.7), "orient": "auto",
                "markerUnits": "userSpaceOnUse",
            })
            d = f"M 0 0 L {self.u(3.2)} {self.u(1.7)} L 0 {self.u(3.4)} Z"
            self.path(marker, d, fill="none" if kind == "open-arrow" else color,
                      stroke=color, stroke_mm=0.25)
        return identifier

    def serialize(self) -> str:
        ET.indent(self.root, space="  ")
        return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
            self.root, encoding="unicode", short_empty_elements=True,
        ) + "\n"


def node_bbox(node: dict) -> tuple[float, float, float, float]:
    return tuple(finite_number(node[key], f"node.{node.get('id')}.{key}") for key in ("x", "y", "w", "h"))


def source_measurement(spec: dict, reference: dict) -> tuple[dict, dict, str]:
    if not isinstance(reference, dict):
        raise RenderError("measurement_ref must be an object")
    source_id, measurement_id = reference.get("source"), reference.get("id")
    source = spec.get("sources", {}).get(source_id)
    if not source:
        raise RenderError(f"Unknown measurement source: {source_id}")
    measurement = source.get("measurements", {}).get(measurement_id)
    if not measurement:
        raise RenderError(f"Unknown measurement {measurement_id!r} in source {source_id!r}")
    return source, measurement, measurement_id


def render_text_node(builder: SVGBuilder, node: dict, parent: ET.Element, text: str) -> None:
    x, y, w, h = node_bbox(node)
    theme = builder.theme
    colors = theme["colors"]
    fill = node.get("fill", "none")
    stroke = node.get("stroke", "none")
    if node.get("uncertainty_refs"):
        stroke = node.get("stroke", colors["missing"])
    builder.rect(
        parent, x, y, w, h, fill=fill, stroke=stroke,
        stroke_mm=float(node.get("stroke_mm", theme["stroke_mm"])),
        radius_mm=float(node.get("radius_mm", theme["corner_radius_mm"] if fill != "none" else 0)),
        stroke_dasharray="4 3" if node.get("uncertainty_refs") else None,
    )
    padding = float(node.get("padding_mm", theme["padding_mm"] if fill != "none" else 0.3))
    builder.text(
        parent, text, x + padding, y + padding, max(0.1, w - 2 * padding), max(0.1, h - 2 * padding),
        size_pt=float(node.get("font_size_pt", theme["font_size_pt"]["body"])),
        min_size_pt=float(node.get("min_font_size_pt", theme["font_size_pt"]["minimum"])),
        color=node.get("color", colors["ink"]), bold=bool(node.get("bold", False)),
        align=node.get("align", "left"), valign=node.get("valign", "middle"),
        identifier=f"text-{node['id']}",
    )


def render_icon(builder: SVGBuilder, node: dict, parent: ET.Element) -> None:
    x, y, w, h = node_bbox(node)
    colors = builder.theme["colors"]
    accent = node.get("accent", colors["accent"])
    secondary = node.get("secondary", colors["secondary"])
    fill = node.get("icon_fill", colors["light_blue"])
    stroke_mm = float(node.get("stroke_mm", 0.4))
    label = node.get("label", "")
    label_h = min(8.0, h * 0.25) if label else 0.0
    ix, iy, iw, ih = x, y, w, h - label_h
    cx, cy = ix + iw / 2, iy + ih / 2
    kind = node.get("icon", "sample")
    group = builder.group(parent, f"icon-{node['id']}-artwork")
    if kind == "cell":
        builder.ellipse(group, cx, cy, iw * 0.43, ih * 0.43, fill, accent, stroke_mm)
        builder.circle(group, cx + iw * 0.08, cy - ih * 0.03, min(iw, ih) * 0.13, colors["purple"], colors["ink"], 0.25)
        for dx, dy in ((-0.22, -0.12), (-0.17, 0.18), (0.23, 0.15)):
            builder.ellipse(group, cx + iw * dx, cy + ih * dy, iw * 0.07, ih * 0.035, colors["light_teal"], colors["teal"], 0.2)
    elif kind == "tissue":
        for row in range(3):
            for col in range(4):
                builder.ellipse(group, ix + iw * (col + 0.5) / 4, iy + ih * (row + 0.5) / 3,
                                iw * 0.105, ih * 0.13, fill, accent, 0.25)
                builder.circle(group, ix + iw * (col + 0.5) / 4, iy + ih * (row + 0.5) / 3,
                               min(iw, ih) * 0.025, colors["purple"])
    elif kind == "molecule":
        points = [(0.25, 0.50), (0.45, 0.25), (0.68, 0.35), (0.72, 0.68), (0.43, 0.76)]
        for a, b in zip(points, points[1:] + points[:1]):
            builder.line(group, ix + iw * a[0], iy + ih * a[1], ix + iw * b[0], iy + ih * b[1], colors["ink"], 0.35)
        for index, (px, py) in enumerate(points):
            builder.circle(group, ix + iw * px, iy + ih * py, min(iw, ih) * 0.085,
                           accent if index % 2 == 0 else secondary, colors["background"], 0.25)
    elif kind == "membrane":
        for col in range(7):
            px = ix + iw * (col + 0.5) / 7
            for py, direction in ((iy + ih * 0.32, 1), (iy + ih * 0.68, -1)):
                builder.circle(group, px, py, min(iw / 7, ih) * 0.10, accent, colors["ink"], 0.15)
                builder.line(group, px, py + direction * ih * 0.04, px, py + direction * ih * 0.19, colors["muted"], 0.25)
    elif kind == "dna":
        left, right = [], []
        for step in range(25):
            t = step / 24
            px1 = ix + iw * (0.30 + 0.16 * math.sin(t * math.pi * 4))
            px2 = ix + iw * (0.70 - 0.16 * math.sin(t * math.pi * 4))
            py = iy + ih * t
            left.append((px1, py)); right.append((px2, py))
            if step % 3 == 0:
                builder.line(group, px1, py, px2, py, colors["muted"], 0.18)
        for points, color in ((left, accent), (right, secondary)):
            d = "M " + " L ".join(f"{builder.u(px)} {builder.u(py)}" for px, py in points)
            builder.path(group, d, stroke=color, stroke_mm=0.4)
    elif kind == "protein":
        points = []
        for step in range(16):
            angle = 2 * math.pi * step / 16
            radius = 0.30 + 0.055 * math.sin(step * 2.3)
            points.append((cx + iw * radius * math.cos(angle), cy + ih * radius * math.sin(angle)))
        d = "M " + " L ".join(f"{builder.u(px)} {builder.u(py)}" for px, py in points) + " Z"
        builder.path(group, d, fill=colors["light_orange"], stroke=secondary, stroke_mm=0.45)
    elif kind in {"particle", "catalyst"}:
        if kind == "catalyst":
            points = [(cx + iw * 0.35 * math.cos(math.pi / 3 * k), cy + ih * 0.35 * math.sin(math.pi / 3 * k)) for k in range(6)]
            d = "M " + " L ".join(f"{builder.u(px)} {builder.u(py)}" for px, py in points) + " Z"
            builder.path(group, d, fill=fill, stroke=accent, stroke_mm=0.45)
        else:
            builder.circle(group, cx, cy, min(iw, ih) * 0.30, fill, accent, stroke_mm)
        for angle in (0, 120, 240):
            rad = math.radians(angle)
            builder.circle(group, cx + iw * 0.25 * math.cos(rad), cy + ih * 0.25 * math.sin(rad),
                           min(iw, ih) * 0.055, secondary)
    elif kind in {"device", "sample"}:
        layer_colors = [colors["light_gray"], colors["light_blue"], colors["light_orange"], colors["light_teal"]]
        for index in range(4):
            builder.rect(group, ix + iw * 0.15, iy + ih * (0.14 + index * 0.18), iw * 0.70, ih * 0.15,
                         layer_colors[index], accent if index == 1 else colors["border"], 0.25, 0.4)
    elif kind == "flask":
        d = (f"M {builder.u(cx - iw * 0.10)} {builder.u(iy + ih * 0.12)} "
             f"L {builder.u(cx - iw * 0.10)} {builder.u(iy + ih * 0.42)} "
             f"L {builder.u(ix + iw * 0.20)} {builder.u(iy + ih * 0.82)} "
             f"Q {builder.u(cx)} {builder.u(iy + ih * 0.96)} {builder.u(ix + iw * 0.80)} {builder.u(iy + ih * 0.82)} "
             f"L {builder.u(cx + iw * 0.10)} {builder.u(iy + ih * 0.42)} "
             f"L {builder.u(cx + iw * 0.10)} {builder.u(iy + ih * 0.12)} Z")
        builder.path(group, d, fill=colors["background"], stroke=accent, stroke_mm=0.45)
        builder.path(group, f"M {builder.u(ix + iw * 0.29)} {builder.u(iy + ih * 0.66)} L {builder.u(ix + iw * 0.71)} {builder.u(iy + ih * 0.66)} L {builder.u(ix + iw * 0.80)} {builder.u(iy + ih * 0.82)} Q {builder.u(cx)} {builder.u(iy + ih * 0.93)} {builder.u(ix + iw * 0.20)} {builder.u(iy + ih * 0.82)} Z", fill=colors["sky"], stroke="none")
    elif kind == "microscope":
        builder.path(group, f"M {builder.u(ix + iw * 0.34)} {builder.u(iy + ih * 0.16)} L {builder.u(ix + iw * 0.56)} {builder.u(iy + ih * 0.36)} L {builder.u(ix + iw * 0.45)} {builder.u(iy + ih * 0.47)}", stroke=accent, stroke_mm=1.2)
        builder.path(group, f"M {builder.u(ix + iw * 0.55)} {builder.u(iy + ih * 0.34)} Q {builder.u(ix + iw * 0.78)} {builder.u(iy + ih * 0.58)} {builder.u(ix + iw * 0.52)} {builder.u(iy + ih * 0.78)}", stroke=colors["ink"], stroke_mm=0.8)
        builder.line(group, ix + iw * 0.20, iy + ih * 0.82, ix + iw * 0.80, iy + ih * 0.82, colors["ink"], 0.65)
        builder.line(group, ix + iw * 0.28, iy + ih * 0.62, ix + iw * 0.58, iy + ih * 0.62, secondary, 0.45)
    elif kind == "droplet":
        d = f"M {builder.u(cx)} {builder.u(iy + ih * 0.10)} C {builder.u(ix + iw * 0.25)} {builder.u(iy + ih * 0.45)} {builder.u(ix + iw * 0.20)} {builder.u(iy + ih * 0.70)} {builder.u(cx)} {builder.u(iy + ih * 0.84)} C {builder.u(ix + iw * 0.80)} {builder.u(iy + ih * 0.70)} {builder.u(ix + iw * 0.75)} {builder.u(iy + ih * 0.45)} {builder.u(cx)} {builder.u(iy + ih * 0.10)} Z"
        builder.path(group, d, fill=colors["sky"], stroke=accent, stroke_mm=0.4)
    elif kind == "leaf":
        builder.ellipse(group, cx, cy, iw * 0.28, ih * 0.40, colors["light_teal"], colors["teal"], 0.45, transform=f"rotate(-25 {builder.u(cx)} {builder.u(cy)})")
        builder.line(group, ix + iw * 0.32, iy + ih * 0.78, ix + iw * 0.68, iy + ih * 0.22, colors["teal"], 0.35)
    elif kind == "light":
        builder.circle(group, cx, cy, min(iw, ih) * 0.20, colors["yellow"], colors["secondary"], 0.35)
        for index in range(8):
            angle = index * math.pi / 4
            builder.line(group, cx + iw * 0.29 * math.cos(angle), cy + ih * 0.29 * math.sin(angle),
                         cx + iw * 0.42 * math.cos(angle), cy + ih * 0.42 * math.sin(angle), colors["yellow"], 0.4)
    elif kind == "electron":
        builder.circle(group, cx, cy, min(iw, ih) * 0.30, colors["light_blue"], accent, 0.4)
        builder.text(group, "−", ix, iy, iw, ih, size_pt=min(22.0, ih * 2.2), min_size_pt=7,
                     color=accent, bold=True, align="center", valign="middle")
    elif kind == "magnet":
        d = f"M {builder.u(ix + iw * 0.25)} {builder.u(iy + ih * 0.20)} L {builder.u(ix + iw * 0.25)} {builder.u(iy + ih * 0.60)} Q {builder.u(cx)} {builder.u(iy + ih * 0.92)} {builder.u(ix + iw * 0.75)} {builder.u(iy + ih * 0.60)} L {builder.u(ix + iw * 0.75)} {builder.u(iy + ih * 0.20)}"
        builder.path(group, d, stroke=secondary, stroke_mm=1.7)
        builder.line(group, ix + iw * 0.15, iy + ih * 0.20, ix + iw * 0.35, iy + ih * 0.20, accent, 1.8)
        builder.line(group, ix + iw * 0.65, iy + ih * 0.20, ix + iw * 0.85, iy + ih * 0.20, accent, 1.8)
    else:
        raise RenderError(f"Unsupported icon {kind!r}; use a custom shape/path or a documented icon")
    if label:
        builder.text(parent, label, x, y + h - label_h, w, label_h,
                     size_pt=float(node.get("font_size_pt", builder.theme["font_size_pt"]["label"])),
                     min_size_pt=float(node.get("min_font_size_pt", builder.theme["font_size_pt"]["minimum"])),
                     color=node.get("color", colors["ink"]), bold=bool(node.get("bold", False)),
                     align=node.get("align", "center"), valign="middle", identifier=f"label-{node['id']}")


def render_shape(builder: SVGBuilder, node: dict, parent: ET.Element) -> None:
    x, y, w, h = node_bbox(node)
    colors = builder.theme["colors"]
    fill = node.get("fill", colors["light_gray"])
    stroke = node.get("stroke", colors["border"])
    shape = node.get("shape", "rect")
    if shape == "rect":
        builder.rect(parent, x, y, w, h, fill, stroke, float(node.get("stroke_mm", 0.35)), float(node.get("radius_mm", 0)))
    elif shape == "circle":
        builder.circle(parent, x + w / 2, y + h / 2, min(w, h) / 2, fill, stroke, float(node.get("stroke_mm", 0.35)))
    elif shape == "ellipse":
        builder.ellipse(parent, x + w / 2, y + h / 2, w / 2, h / 2, fill, stroke, float(node.get("stroke_mm", 0.35)))
    elif shape == "path":
        if not node.get("d"):
            raise RenderError(f"Path node {node['id']} requires d")
        view = node.get("view_box", [0, 0, 100, 100])
        if len(view) != 4 or view[2] <= 0 or view[3] <= 0:
            raise RenderError("view_box must be [min_x,min_y,width,height]")
        group = builder.group(parent, f"path-{node['id']}-local", transform=(
            f"translate({builder.u(x)} {builder.u(y)}) scale({builder.n(w * builder.scale / view[2])} {builder.n(h * builder.scale / view[3])}) translate({builder.n(-view[0])} {builder.n(-view[1])})"
        ))
        builder.path(group, node["d"], fill=fill, stroke=stroke, stroke_mm=float(node.get("stroke_mm", 0.35)) / max(w / view[2], 1e-9))
    else:
        raise RenderError(f"Unsupported shape: {shape}")
    if node.get("text"):
        padding = float(node.get("padding_mm", 1.0))
        builder.text(parent, node["text"], x + padding, y + padding, w - 2 * padding, h - 2 * padding,
                     size_pt=float(node.get("font_size_pt", builder.theme["font_size_pt"]["label"])),
                     min_size_pt=float(node.get("min_font_size_pt", builder.theme["font_size_pt"]["minimum"])),
                     color=node.get("color", colors["ink"]), bold=bool(node.get("bold", False)),
                     align=node.get("align", "center"), valign=node.get("valign", "middle"), identifier=f"text-{node['id']}")


def render_stack(builder: SVGBuilder, node: dict, parent: ET.Element) -> None:
    x, y, w, h = node_bbox(node)
    layers = node.get("layers", [])
    if not layers:
        raise RenderError(f"Stack {node['id']} requires layers")
    weights = [float(layer.get("weight", 1)) for layer in layers]
    if any(weight <= 0 for weight in weights):
        raise RenderError("Stack layer weights must be positive")
    total = sum(weights)
    offset = 0.0
    for index, (layer, weight) in enumerate(zip(layers, weights)):
        fraction = weight / total
        if node.get("orientation", "horizontal") == "vertical":
            lx, ly, lw, lh = x + w * offset, y, w * fraction, h
        else:
            lx, ly, lw, lh = x, y + h * offset, w, h * fraction
        builder.rect(parent, lx, ly, lw, lh, layer.get("fill", builder.theme["category_cycle"][index % 6]),
                     layer.get("stroke", builder.theme["colors"]["background"]), 0.25, 0)
        if layer.get("label"):
            builder.text(parent, layer["label"], lx + 0.8, ly + 0.3, max(0.2, lw - 1.6), max(0.2, lh - 0.6),
                         size_pt=float(layer.get("font_size_pt", node.get("font_size_pt", 7.5))),
                         min_size_pt=float(layer.get("min_font_size_pt", builder.theme["font_size_pt"]["minimum"])),
                         color=layer.get("color", builder.theme["colors"]["ink"]),
                         align="center", valign="middle", identifier=f"text-{node['id']}-{index}")
        offset += fraction


def nice_limits(minimum: float, maximum: float, include_zero: bool = False) -> tuple[float, float, list[float]]:
    if include_zero:
        minimum = min(0.0, minimum); maximum = max(0.0, maximum)
    if not math.isfinite(minimum) or not math.isfinite(maximum):
        raise RenderError("Chart limits are not finite")
    if minimum == maximum:
        delta = abs(minimum) * 0.1 or 1.0
        minimum -= delta; maximum += delta
    span = maximum - minimum
    raw_step = span / 4
    magnitude = 10 ** math.floor(math.log10(raw_step))
    residual = raw_step / magnitude
    step = magnitude * (1 if residual <= 1 else 2 if residual <= 2 else 2.5 if residual <= 2.5 else 5 if residual <= 5 else 10)
    low = math.floor(minimum / step) * step
    high = math.ceil(maximum / step) * step
    ticks = []
    value = low
    while value <= high + step * 1e-6:
        ticks.append(0.0 if abs(value) < step * 1e-9 else value)
        value += step
    return low, high, ticks


def resolve_series(spec: dict, node: dict) -> list[dict]:
    resolved = []
    for series in node.get("series", []):
        current = copy.deepcopy(series)
        points = []
        for point in series.get("points", []):
            item = copy.deepcopy(point)
            if point.get("measurement_ref"):
                _, measurement, _ = source_measurement(spec, point["measurement_ref"])
                item["y"] = measurement.get("value")
                item["x"] = point.get("x", measurement.get("x"))
                item["error_low"] = point.get("error_low", measurement.get("error_low"))
                item["error_high"] = point.get("error_high", measurement.get("error_high"))
                item["unit"] = measurement.get("unit")
                item["conditions"] = measurement.get("conditions")
            points.append(item)
        current["points"] = points
        resolved.append(current)
    return resolved


def marker_shape(builder: SVGBuilder, parent: ET.Element, kind: str, cx: float, cy: float, size: float,
                 fill: str, stroke: str) -> None:
    if kind == "square":
        builder.rect(parent, cx - size / 2, cy - size / 2, size, size, fill, stroke, 0.2)
    elif kind == "triangle":
        d = f"M {builder.u(cx)} {builder.u(cy - size / 2)} L {builder.u(cx + size / 2)} {builder.u(cy + size / 2)} L {builder.u(cx - size / 2)} {builder.u(cy + size / 2)} Z"
        builder.path(parent, d, fill=fill, stroke=stroke, stroke_mm=0.2)
    elif kind == "diamond":
        d = f"M {builder.u(cx)} {builder.u(cy - size / 2)} L {builder.u(cx + size / 2)} {builder.u(cy)} L {builder.u(cx)} {builder.u(cy + size / 2)} L {builder.u(cx - size / 2)} {builder.u(cy)} Z"
        builder.path(parent, d, fill=fill, stroke=stroke, stroke_mm=0.2)
    else:
        builder.circle(parent, cx, cy, size / 2, fill, stroke, 0.2)


def render_chart(builder: SVGBuilder, spec: dict, node: dict, parent: ET.Element) -> None:
    if node.get("chart_type") == "heatmap":
        render_heatmap(builder, spec, node, parent)
        return
    x, y, w, h = node_bbox(node)
    colors = builder.theme["colors"]
    builder.rect(parent, x, y, w, h, node.get("fill", colors["background"]), node.get("stroke", "none"), 0.25, 1.0)
    title_h = 6.0 if node.get("title") else 0.0
    if title_h:
        builder.text(parent, node["title"], x + 2, y + 0.8, w - 4, 4.8,
                     size_pt=float(node.get("font_size_pt", 8.5)), min_size_pt=7,
                     color=colors["ink"], bold=True, align="left", valign="middle")
    left = float(node.get("axis_padding_left_mm", 13.0))
    bottom = float(node.get("axis_padding_bottom_mm", 12.0))
    px, py = x + left, y + title_h + 4.0
    pw, ph = w - left - 4.0, h - title_h - bottom - 4.0
    if pw <= 10 or ph <= 8:
        # A tight panel should still plot something: shrink the gutters once and only
        # then report that the chart cannot carry axes and labels.
        left, bottom = min(left, max(7.0, w * 0.22)), min(bottom, max(7.0, h * 0.24))
        px, py = x + left, y + title_h + 2.5
        pw, ph = w - left - 3.0, h - title_h - bottom - 2.5
        builder.fit_findings.append({
            "object": f"chart-{node['id']}", "status": "shrunk",
            "notes": [f"axis gutters reduced to {left:.1f}/{bottom:.1f} mm to keep the plot area usable"],
            "declared_min_pt": None, "used_pt": None, "box_mm": [round(w, 2), round(h, 2)],
            "text_preview": node.get("title", ""),
        })
    if pw <= 8 or ph <= 6:
        raise RenderError(f"Chart {node['id']} is too small for axes and labels")
    series = resolve_series(spec, node)
    if not series:
        raise RenderError(f"Chart {node['id']} has no series")
    for index, item in enumerate(series):
        item.setdefault("color", builder.theme["category_cycle"][index % 6])
        item.setdefault("marker", ["circle", "square", "triangle", "diamond"][index % 4])
        item.setdefault("label", f"Series {index + 1}")
    kind = node.get("chart_type", "bar")
    numeric_y = [float(p["y"]) for s in series for p in s["points"] if p.get("y") is not None]
    if not numeric_y:
        raise RenderError(f"Chart {node['id']} contains no reported numeric values")
    errors = []
    for s in series:
        for p in s["points"]:
            if p.get("y") is not None:
                errors.extend([float(p["y"]) - float(p.get("error_low") or 0), float(p["y"]) + float(p.get("error_high") or 0)])
    ymin, ymax, yticks = nice_limits(min(errors or numeric_y), max(errors or numeric_y), include_zero=(kind == "bar"))
    if node.get("y_min") is not None: ymin = float(node["y_min"])
    if node.get("y_max") is not None: ymax = float(node["y_max"])
    if ymin >= ymax:
        raise RenderError("Chart y_min must be less than y_max")
    yticks = [v for v in yticks if ymin <= v <= ymax] or [ymin, ymax]
    y_unit = node.get("y_unit") or next((p.get("unit") for s in series for p in s["points"] if p.get("unit")), "")
    for tick in yticks:
        ty = py + ph * (1 - (tick - ymin) / (ymax - ymin))
        builder.line(parent, px, ty, px + pw, ty, colors["light_gray"], 0.2)
        builder.text(parent, format_number(tick), x, ty - 1.7, left - 2, 3.4,
                     size_pt=7, min_size_pt=7, color=colors["muted"], align="right", valign="middle")
    builder.line(parent, px, py, px, py + ph, colors["ink"], 0.3)
    builder.line(parent, px, py + ph, px + pw, py + ph, colors["ink"], 0.3)
    ylabel = node.get("y_axis_label") or node.get("y_label", "Value") + (f" ({y_unit})" if y_unit and y_unit not in node.get("y_label", "") else "")
    label_group = builder.group(parent, f"axis-y-label-{node['id']}", transform=f"translate({builder.u(x + 3.3)} {builder.u(py + ph / 2)}) rotate(-90)")
    builder.text(label_group, ylabel, -ph / 2, -2.2, ph, 4.4, size_pt=7.5, min_size_pt=7,
                 color=colors["ink"], align="center", valign="middle")
    if kind == "bar":
        categories = node.get("categories") or [p.get("x") for p in series[0]["points"]]
        if not categories or any(category is None for category in categories):
            raise RenderError("Bar charts require categorical x values")
        lookup = [{str(p.get("x")): p for p in s["points"]} for s in series]
        slot = pw / len(categories)
        bar_w = slot * 0.70 / len(series)
        for category_index, category in enumerate(categories):
            center = px + slot * (category_index + 0.5)
            for series_index, item in enumerate(series):
                point = lookup[series_index].get(str(category))
                if not point:
                    continue
                bx = center - slot * 0.35 + series_index * bar_w
                value = point.get("y")
                if value is None:
                    builder.text(parent, "NA", bx, py + ph - 5.0, bar_w, 4.0, size_pt=7, min_size_pt=7,
                                 color=colors["missing"], align="center", valign="middle")
                    continue
                value = float(value)
                zero_y = py + ph * (1 - (0 - ymin) / (ymax - ymin))
                value_y = py + ph * (1 - (value - ymin) / (ymax - ymin))
                builder.rect(parent, bx, min(zero_y, value_y), bar_w * 0.88, max(0.15, abs(zero_y - value_y)),
                             item["color"], colors["ink"], 0.15, 0.25,
                             data_measurement=json.dumps(point.get("measurement_ref"), sort_keys=True) if point.get("measurement_ref") else None)
                if point.get("error_low") is not None or point.get("error_high") is not None:
                    low = value - float(point.get("error_low") or 0); high = value + float(point.get("error_high") or 0)
                    ey1 = py + ph * (1 - (low - ymin) / (ymax - ymin)); ey2 = py + ph * (1 - (high - ymin) / (ymax - ymin))
                    builder.line(parent, bx + bar_w * 0.44, ey1, bx + bar_w * 0.44, ey2, colors["ink"], 0.25)
                    builder.line(parent, bx + bar_w * 0.20, ey2, bx + bar_w * 0.68, ey2, colors["ink"], 0.25)
                    builder.line(parent, bx + bar_w * 0.20, ey1, bx + bar_w * 0.68, ey1, colors["ink"], 0.25)
                if node.get("show_values"):
                    builder.text(parent, format_number(value, int(node.get("precision", 2))), bx - 0.5,
                                 value_y - 4.2 if value >= 0 else value_y + 0.4, bar_w + 1, 3.8,
                                 size_pt=7, min_size_pt=7, color=colors["ink"], align="center", valign="middle")
            builder.text(parent, str(category), center - slot * 0.48, py + ph + 1.3, slot * 0.96, 5.5,
                         size_pt=float(node.get("tick_font_size_pt", 7.0)), min_size_pt=7,
                         color=colors["ink"], align="center", valign="top")
        xlabel = node.get("x_label", "")
    else:
        reported_points = [p for s in series for p in s["points"] if p.get("y") is not None]
        if any(p.get("x") is None for p in reported_points):
            raise RenderError("Line/scatter charts require numeric x for every reported point")
        numeric_x = [float(p["x"]) for s in series for p in s["points"] if p.get("x") is not None]
        if not numeric_x:
            raise RenderError("Line/scatter charts require at least one numeric x value")
        xmin, xmax, xticks = nice_limits(min(numeric_x), max(numeric_x), include_zero=False)
        if node.get("x_min") is not None: xmin = float(node["x_min"])
        if node.get("x_max") is not None: xmax = float(node["x_max"])
        if xmin >= xmax:
            raise RenderError("Chart x_min must be less than x_max")
        def sx(value): return px + pw * (float(value) - xmin) / (xmax - xmin)
        def sy(value): return py + ph * (1 - (float(value) - ymin) / (ymax - ymin))
        for tick in xticks:
            if not xmin <= tick <= xmax: continue
            tx = sx(tick)
            builder.line(parent, tx, py + ph, tx, py + ph + 1.0, colors["ink"], 0.25)
            builder.text(parent, format_number(tick), tx - 5, py + ph + 1.4, 10, 3.8,
                         size_pt=7, min_size_pt=7, color=colors["muted"], align="center", valign="top")
        for item in series:
            if node.get("show_missing", False):
                for point in item["points"]:
                    if point.get("y") is None and point.get("x") is not None:
                        missing_x = sx(point["x"])
                        builder.line(parent, missing_x - 1.0, py + ph - 4.5, missing_x + 1.0, py + ph - 2.5, colors["missing"], 0.3)
                        builder.line(parent, missing_x - 1.0, py + ph - 2.5, missing_x + 1.0, py + ph - 4.5, colors["missing"], 0.3)
                        builder.text(parent, "NA", missing_x - 3, py + ph - 9.0, 6, 3.5,
                                     size_pt=7, min_size_pt=7, color=colors["missing"], align="center")
            segments, segment = [], []
            for point in item["points"]:
                if point.get("y") is None:
                    if segment: segments.append(segment); segment = []
                    continue
                segment.append(point)
            if segment: segments.append(segment)
            if kind == "line":
                for points in segments:
                    if len(points) > 1:
                        d = "M " + " L ".join(f"{builder.u(sx(p['x']))} {builder.u(sy(p['y']))}" for p in points)
                        builder.path(parent, d, stroke=item["color"], stroke_mm=0.45,
                                     stroke_dasharray=item.get("dash"))
            for point in [p for p in item["points"] if p.get("y") is not None]:
                cx, cy = sx(point["x"]), sy(point["y"])
                marker_shape(builder, parent, item["marker"], cx, cy, 2.0, item["color"], colors["background"])
                if point.get("error_low") is not None or point.get("error_high") is not None:
                    low = float(point["y"]) - float(point.get("error_low") or 0)
                    high = float(point["y"]) + float(point.get("error_high") or 0)
                    builder.line(parent, cx, sy(low), cx, sy(high), colors["ink"], 0.25)
                if node.get("show_values"):
                    builder.text(parent, format_number(float(point["y"]), int(node.get("precision", 2))), cx - 4, cy - 5, 8, 3.5,
                                 size_pt=7, min_size_pt=7, color=colors["ink"], align="center")
        xlabel = node.get("x_label", "x") + (f" ({node['x_unit']})" if node.get("x_unit") and node["x_unit"] not in node.get("x_label", "") else "")
    if xlabel:
        builder.text(parent, xlabel, px, y + h - 4.7, pw, 4.0, size_pt=7.5, min_size_pt=7,
                     color=colors["ink"], align="center", valign="middle")
    if node.get("show_legend", len(series) > 1):
        legend_x = px + pw * 0.35
        for index, item in enumerate(series):
            lx = legend_x + index * min(28.0, pw * 0.65 / len(series))
            marker_shape(builder, parent, item["marker"], lx, py - 2.0, 1.8, item["color"], colors["background"])
            builder.text(parent, item["label"], lx + 1.7, py - 4.0, min(24.0, pw * 0.65 / len(series) - 2), 4.0,
                         size_pt=7, min_size_pt=7, color=colors["ink"], valign="middle")


def render_heatmap(builder: SVGBuilder, spec: dict, node: dict, parent: ET.Element) -> None:
    x, y, w, h = node_bbox(node)
    rows, columns = node.get("rows", []), node.get("columns", [])
    values = node.get("values", [])
    if not rows or not columns or len(values) != len(rows) or any(len(row) != len(columns) for row in values):
        raise RenderError("Heatmap rows, columns, and rectangular values are required")
    resolved = []
    for row in values:
        output_row = []
        for cell in row:
            if isinstance(cell, dict) and cell.get("measurement_ref"):
                _, measurement, _ = source_measurement(spec, cell["measurement_ref"])
                output_row.append(measurement.get("value"))
            else:
                output_row.append(cell)
        resolved.append(output_row)
    numeric = [float(v) for row in resolved for v in row if v is not None]
    if not numeric:
        raise RenderError("Heatmap contains no numeric cells")
    vmin = float(node.get("vmin", min(numeric))); vmax = float(node.get("vmax", max(numeric)))
    if vmin >= vmax: raise RenderError("Heatmap vmin must be less than vmax")
    diverging = node.get("scale", "sequential") == "diverging"
    center = float(node.get("vcenter", 0.0))
    palette = builder.theme["diverging_scale" if diverging else "sequential_scale"]
    metrics = builder.metrics
    label_size = float(node.get("label_font_size_pt", 7.0))
    value_size = float(node.get("value_font_size_pt", 7.0))
    line_height = float(builder.theme.get("line_height", 1.22))
    # The label gutter is measured from the real font so that a long entity name
    # cannot push the row label across the first data column.
    widest_row = max((metrics.width(str(name), label_size) for name in rows), default=0.0)
    left = float(node.get("row_label_width_mm", min(max(9.0, widest_row + 2.0), max(9.0, w * 0.34))))
    right = float(node.get("colorbar_width_mm", 12.0))
    pw = w - left - right
    if pw <= 5:
        right = max(6.0, right * 0.55)
        pw = w - left - right
    if pw <= 5: raise RenderError("Heatmap is too narrow for its label gutter and colour bar")
    cw, ch = pw / len(columns), 0.0
    column_lines = [metrics.wrap(str(name), max(2.0, cw - 0.8), label_size) for name in columns]
    label_line_mm = label_size * 25.4 / 72.0 * line_height
    top = float(node.get("top_pad_mm", 2.0)) + max(len(lines) for lines in column_lines) * label_line_mm + 1.2
    bottom = 3.0
    ph = h - top - bottom
    if ph <= 5: raise RenderError("Heatmap is too short for its column labels and data grid")
    ch = ph / len(rows)
    for r, row_name in enumerate(rows):
        builder.text(parent, str(row_name), x, y + top + r * ch, left - 1.5, ch,
                     size_pt=label_size, min_size_pt=7, color=builder.theme["colors"]["ink"],
                     align="right", valign="middle", identifier=f"heat-row-{node['id']}-{r}")
    for c, column_name in enumerate(columns):
        builder.text(parent, str(column_name), x + left + c * cw, y + top - 1.2 - len(column_lines[c]) * label_line_mm,
                     cw, len(column_lines[c]) * label_line_mm, size_pt=label_size, min_size_pt=7,
                     color=builder.theme["colors"]["ink"], align="center", valign="bottom",
                     identifier=f"heat-col-{node['id']}-{c}")
    for r, row_name in enumerate(rows):
        for c, column_name in enumerate(columns):
            value = resolved[r][c]
            if value is None:
                fill = builder.theme["colors"]["light_gray"]
            elif diverging:
                fraction = 0.5 if value == center else 0.5 * (value - center) / (vmax - center) + 0.5 if value >= center else 0.5 - 0.5 * (center - value) / (center - vmin)
                fill = sample_scale(palette, fraction)
            else:
                fill = sample_scale(palette, (float(value) - vmin) / (vmax - vmin))
            cx, cy = x + left + c * cw, y + top + r * ch
            builder.rect(parent, cx, cy, cw, ch, fill, builder.theme["colors"]["background"], 0.2)
            if value is None:
                builder.line(parent, cx + cw * 0.35, cy + ch * 0.35, cx + cw * 0.65, cy + ch * 0.65,
                             builder.theme["colors"]["missing"], 0.25)
            if node.get("show_values", True) and value is not None:
                rgb = hex_rgb(fill); luminance = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
                precision = int(node.get("precision", 2))
                text = format_number(float(value), precision)
                # Drop decimals before shrinking the type below the readable minimum.
                while precision > 0 and metrics.width(text, value_size) > cw - 0.6:
                    precision -= 1
                    text = format_number(float(value), precision)
                if metrics.width(text, value_size) > cw - 0.4:
                    builder.fit_findings.append({
                        "object": f"heat-value-{node['id']}-{r}-{c}", "status": "omitted",
                        "notes": ["numeric cell label omitted: the cell is too narrow for a readable value"],
                        "declared_min_pt": value_size, "used_pt": None,
                        "box_mm": [round(cw, 2), round(ch, 2)], "text_preview": text,
                    })
                    continue
                builder.text(parent, text, cx, cy, cw, ch,
                             size_pt=value_size, min_size_pt=6.0, color="#17202A" if luminance > 0.55 else "#FFFFFF",
                             align="center", valign="middle", identifier=f"heat-value-{node['id']}-{r}-{c}")
    bar_x, bar_y, bar_w, bar_h = x + w - 4.0, y + top, 3.0, ph
    steps = 40
    for index in range(steps):
        fraction = 1 - index / (steps - 1)
        builder.rect(parent, bar_x, bar_y + index * bar_h / steps, bar_w, bar_h / steps + 0.03,
                     sample_scale(palette, fraction), "none")
    builder.text(parent, format_number(vmax), bar_x - 7.5, bar_y - 1.7, 7.0, 3.4, size_pt=7, min_size_pt=7, align="right")
    builder.text(parent, format_number(vmin), bar_x - 7.5, bar_y + bar_h - 1.7, 7.0, 3.4, size_pt=7, min_size_pt=7, align="right")
    unit_text = node.get("unit", "")
    if unit_text:
        builder.text(parent, unit_text, x + left, y - 0.2, pw, 3.4, size_pt=7.5, min_size_pt=7,
                     color=builder.theme["colors"]["ink"], align="left")


def render_legend(builder: SVGBuilder, spec: dict, node: dict, parent: ET.Element, nodes: dict) -> None:
    x, y, w, h = node_bbox(node)
    items = node.get("items")
    target_id = node.get("for")
    if target_id:
        target = nodes.get(target_id)
        if not target:
            raise RenderError(f"Legend target not found: {target_id}")
        if target.get("type") == "chart" and target.get("chart_type") != "heatmap":
            derived = [{"label": s.get("label", f"Series {i + 1}"), "color": s.get("color", builder.theme["category_cycle"][i % 6]),
                        "marker": s.get("marker", ["circle", "square", "triangle", "diamond"][i % 4])}
                       for i, s in enumerate(target.get("series", []))]
            if items and items != derived:
                raise RenderError(f"Legend {node['id']} conflicts with chart {target_id}; omit items to derive them")
            items = derived
    if not items:
        raise RenderError(f"Legend {node['id']} has no items")
    orientation = node.get("orientation", "horizontal")
    count = len(items)
    slot = (w / count) if orientation == "horizontal" else w
    row_h = h if orientation == "horizontal" else h / count
    for index, item in enumerate(items):
        ix = x + index * slot if orientation == "horizontal" else x
        iy = y if orientation == "horizontal" else y + index * row_h
        color = item.get("color", builder.theme["category_cycle"][index % 6])
        marker_shape(builder, parent, item.get("marker", "circle"), ix + 1.5, iy + row_h / 2, 2.2, color, builder.theme["colors"]["background"])
        builder.text(parent, item["label"], ix + 3.5, iy, max(0.2, slot - 4), row_h,
                     size_pt=float(node.get("font_size_pt", 7.5)), min_size_pt=7,
                     color=builder.theme["colors"]["ink"], valign="middle")


def render_image(builder: SVGBuilder, node: dict, parent: ET.Element, spec_path: Path, source_root: str | None) -> None:
    try:
        from PIL import Image
    except ImportError as exc:
        raise RenderError("Image nodes require Pillow to verify native pixel dimensions") from exc
    x, y, w, h = node_bbox(node)
    image_path = resolve_resource(node.get("path", ""), spec_path, source_root)
    if not image_path.is_file():
        raise RenderError(f"Source image not found: {image_path}")
    mime = mimetypes.guess_type(image_path.name)[0]
    if mime not in {"image/png", "image/jpeg"}:
        raise RenderError("Only source PNG/JPEG images are supported as editable raster image objects")
    with Image.open(image_path) as image:
        native_w, native_h = image.size
        image.verify()
    if native_w <= 0 or native_h <= 0:
        raise RenderError("Invalid source image dimensions")
    label_h = 6.0 if node.get("label") else 0.0
    available_h = h - label_h
    factor = min(w / native_w, available_h / native_h)
    display_w, display_h = native_w * factor, native_h * factor
    dx, dy = x + (w - display_w) / 2, y + (available_h - display_h) / 2
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    ET.SubElement(parent, builder.tag("image"), {
        "id": f"image-{node['id']}", "x": builder.u(dx), "y": builder.u(dy),
        "width": builder.u(display_w), "height": builder.u(display_h),
        "preserveAspectRatio": "xMidYMid meet", f"{{{XLINK_NS}}}href": f"data:{mime};base64,{encoded}",
        "data-source-path": str(image_path), "data-native-width": str(native_w), "data-native-height": str(native_h),
    })
    builder.rect(parent, dx, dy, display_w, display_h, "none", builder.theme["colors"]["border"], 0.25)
    scale = node.get("scale_bar")
    if scale:
        _, measurement, _ = source_measurement(builder.spec, scale["measurement_ref"])
        if measurement.get("value") is None:
            raise RenderError("A scale bar cannot be computed from an unreported measurement")
        pixels = finite_number(scale.get("source_pixel_length"), "scale_bar.source_pixel_length")
        if pixels <= 0:
            raise RenderError("scale_bar.source_pixel_length must be positive")
        bar_w = display_w * pixels / native_w
        if bar_w > display_w * 0.8:
            raise RenderError("Scale bar exceeds 80% of displayed image width; check calibration")
        bx, by = dx + display_w - bar_w - 2.0, dy + display_h - 4.0
        label_w = min(display_w - 1.0, max(10.0, bar_w + 2.0))
        label_x = bx + bar_w / 2 - label_w / 2
        label_x = max(dx + 0.5, min(label_x, dx + display_w - label_w - 0.5))
        builder.rect(parent, label_x - 0.5, by - 4.0, label_w + 1.0, 7.0, "#FFFFFF", "none", opacity="0.85")
        builder.line(parent, bx, by, bx + bar_w, by, "#000000", 0.55, stroke_linecap="butt")
        builder.text(parent, f"{format_number(measurement['value'], int(scale.get('precision', 2)))} {measurement['unit']}",
                     label_x, by - 4.0, label_w, 3.4, size_pt=7, min_size_pt=7,
                     color="#000000", align="center", valign="middle")
    if node.get("label"):
        builder.text(parent, node["label"], x, y + h - label_h, w, label_h,
                     size_pt=7.5, min_size_pt=7, color=builder.theme["colors"]["ink"], align="center", valign="middle")


def edge_path(builder: SVGBuilder, edge: dict, nodes: dict) -> tuple[str, float, float]:
    source, target = nodes.get(edge["from"]), nodes.get(edge["to"])
    if not source or not target:
        raise RenderError(f"Edge {edge['id']} has an unknown endpoint")
    sx, sy, sw, sh = node_bbox(source); tx, ty, tw, th = node_bbox(target)
    scx, scy, tcx, tcy = sx + sw / 2, sy + sh / 2, tx + tw / 2, ty + th / 2
    dx, dy = tcx - scx, tcy - scy
    if abs(dx) + abs(dy) < 1e-9:
        raise RenderError(f"Edge {edge['id']} has coincident endpoints")
    def trim(cx, cy, w, h, toward_x, toward_y):
        vx, vy = toward_x - cx, toward_y - cy
        factors = []
        if abs(vx) > 1e-9: factors.append((w / 2) / abs(vx))
        if abs(vy) > 1e-9: factors.append((h / 2) / abs(vy))
        factor = min(factors)
        return cx + vx * factor, cy + vy * factor
    start = trim(scx, scy, sw, sh, tcx, tcy)
    end = trim(tcx, tcy, tw, th, scx, scy)
    for key, origin, dimensions in (("from_anchor", (sx, sy), (sw, sh)), ("to_anchor", (tx, ty), (tw, th))):
        anchor = edge.get(key)
        if anchor is not None:
            if not isinstance(anchor, list) or len(anchor) != 2 or any(not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in anchor):
                raise RenderError(f"Edge {edge['id']} {key} must be [x_fraction,y_fraction] within [0,1]")
            point = (origin[0] + dimensions[0] * anchor[0], origin[1] + dimensions[1] * anchor[1])
            if key == "from_anchor":
                start = point
            else:
                end = point
    vx, vy = end[0] - start[0], end[1] - start[1]
    distance = math.hypot(vx, vy)
    start_gap = float(edge.get("start_gap_mm", 0.8))
    end_gap = float(edge.get("end_gap_mm", 0.8))
    if distance <= start_gap + end_gap + 1.0:
        raise RenderError(f"Edge {edge['id']} is too short after endpoint clearance")
    ux, uy = vx / distance, vy / distance
    start = (start[0] + ux * start_gap, start[1] + uy * start_gap)
    end = (end[0] - ux * end_gap, end[1] - uy * end_gap)
    geometry = edge.get("geometry", "straight")
    if geometry == "curve":
        bend = float(edge.get("bend_mm", 6.0))
        length = math.hypot(dx, dy)
        control_x = (start[0] + end[0]) / 2 - dy / length * bend
        control_y = (start[1] + end[1]) / 2 + dx / length * bend
        d = f"M {builder.u(start[0])} {builder.u(start[1])} Q {builder.u(control_x)} {builder.u(control_y)} {builder.u(end[0])} {builder.u(end[1])}"
        label_x, label_y = (start[0] + 2 * control_x + end[0]) / 4, (start[1] + 2 * control_y + end[1]) / 4
    elif geometry == "elbow":
        mid_x = (start[0] + end[0]) / 2
        d = f"M {builder.u(start[0])} {builder.u(start[1])} L {builder.u(mid_x)} {builder.u(start[1])} L {builder.u(mid_x)} {builder.u(end[1])} L {builder.u(end[0])} {builder.u(end[1])}"
        label_x, label_y = mid_x, (start[1] + end[1]) / 2
    else:
        d = f"M {builder.u(start[0])} {builder.u(start[1])} L {builder.u(end[0])} {builder.u(end[1])}"
        label_x, label_y = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    return d, label_x, label_y


def edge_label_position(builder: SVGBuilder, path_data: str, preferred: tuple[float, float],
                        width_mm: float, nodes: dict, endpoint_ids: set[str]) -> tuple[float, float, bool, bool]:
    """Move a connector label along its path until it stops covering a node box."""
    try:
        import ga_raster
        subpaths = ga_raster.parse_path(path_data)
        points = subpaths[0][1] if subpaths else []
    except Exception:
        points = []
    if len(points) < 2:
        return preferred[0], preferred[1], False, True

    boxes = []
    for identifier, node in nodes.items():
        if identifier in endpoint_ids or node.get("type") == "legend":
            continue
        if node.get("decorative") or node.get("role") == "decoration":
            continue
        bx, by, bw, bh = node_bbox(node)
        boxes.append((bx - 0.4, by - 0.4, bx + bw + 0.4, by + bh + 0.4))

    def collides(cx: float, cy: float) -> bool:
        left, top = cx - width_mm / 2, cy - 5.4
        right, bottom = left + width_mm, top + 4.6
        for bx1, by1, bx2, by2 in boxes:
            if min(right, bx2) - max(left, bx1) > 0 and min(bottom, by2) - max(top, by1) > 0:
                return True
        return False

    spans = [points]
    lengths = [0.0]
    for points_set in spans:
        for first, second in zip(points_set, points_set[1:]):
            lengths.append(lengths[-1] + math.hypot(second[0] - first[0], second[1] - first[1]))
    total = lengths[-1]
    if total <= 0:
        return preferred[0], preferred[1], False, True

    def sample(fraction: float) -> tuple[float, float]:
        target = total * max(0.0, min(1.0, fraction))
        for (first, second), start, end in zip(zip(points, points[1:]), lengths, lengths[1:]):
            if start <= target <= end and end - start > 1e-9:
                ratio = (target - start) / (end - start)
                return first[0] + (second[0] - first[0]) * ratio, first[1] + (second[1] - first[1]) * ratio
        return points[-1]

    preferred_hit = collides(preferred[0], preferred[1])
    if not preferred_hit:
        return preferred[0], preferred[1], False, False
    for fraction in (0.5, 0.42, 0.58, 0.34, 0.66, 0.28, 0.72):
        candidate = sample(fraction)
        if not collides(candidate[0], candidate[1]):
            return candidate[0], candidate[1], True, False
    return preferred[0], preferred[1], False, True


def render_svg(spec: dict, theme: dict, spec_path: Path, source_root: str | None = None,
               text_policy: str | None = None) -> tuple[str, dict]:
    builder = SVGBuilder(spec, theme)
    if text_policy:
        builder.text_policy = text_policy
    nodes = {node["id"]: node for node in spec.get("nodes", [])}
    if len(nodes) != len(spec.get("nodes", [])):
        raise RenderError("Node IDs must be unique")
    rendered_node_ids = set()
    deferred_legends = []
    for node in spec.get("nodes", []):
        identifier = node.get("id", "")
        if not ID_RE.fullmatch(identifier):
            raise RenderError(f"Invalid node id: {identifier!r}")
        if node.get("type") == "legend":
            deferred_legends.append(node)
            continue
        layer = builder.layer(node.get("layer", "entities"))
        group = builder.group(
            layer, f"node-{identifier}", data_node_id=identifier,
            data_role=node.get("role", "entity"), data_source_refs=" ".join(node.get("source_refs", [])),
            data_bbox_mm=" ".join(builder.n(v) for v in node_bbox(node)),
        )
        kind = node.get("type")
        if kind == "text":
            render_text_node(builder, node, group, node.get("text", ""))
        elif kind == "metric":
            _, measurement, _ = source_measurement(spec, node.get("measurement_ref"))
            value = measurement.get("value")
            formatted = "Not reported" if value is None else format_number(float(value), int(node.get("precision", 2)))
            unit = measurement.get("unit", "")
            value_text = node.get("template", "{formatted} {unit}").format(formatted=formatted, value=value, unit=unit).strip()
            text = (node.get("label", "") + "\n" + value_text).strip()
            render_text_node(builder, node, group, text)
        elif kind == "icon":
            render_icon(builder, node, group)
        elif kind == "shape":
            render_shape(builder, node, group)
        elif kind == "stack":
            render_stack(builder, node, group)
        elif kind == "chart":
            render_chart(builder, spec, node, group)
        elif kind == "image":
            render_image(builder, node, group, spec_path, source_root)
        else:
            raise RenderError(f"Unsupported node type: {kind}")
        rendered_node_ids.add(identifier)
    for edge in spec.get("edges", []):
        if not ID_RE.fullmatch(edge.get("id", "")):
            raise RenderError(f"Invalid edge id: {edge.get('id')!r}")
        relation = edge.get("relation")
        if relation not in RELATIONS:
            raise RenderError(f"Unsupported relation: {relation}")
        d, label_x, label_y = edge_path(builder, edge, nodes)
        color = edge.get("color", builder.theme["colors"]["muted"])
        group = builder.group(builder.layer(edge.get("layer", "connectors")), f"edge-{edge['id']}",
                              data_edge_id=edge["id"], data_relation=relation,
                              data_source_refs=" ".join(edge.get("source_refs", [])))
        marker_kind = "bar" if relation == "inhibits" else "open-arrow" if relation == "contains" else "arrow" if relation in {"sequence", "causes", "activates", "transports", "measures"} else None
        attrs = {}
        if marker_kind:
            attrs["marker-end"] = f"url(#{builder.marker(color, marker_kind)})"
        if edge.get("certainty") == "uncertain" or edge.get("uncertainty_refs"):
            attrs["stroke-dasharray"] = "5 3"
        builder.path(group, d, stroke=color, stroke_mm=float(edge.get("stroke_mm", builder.theme["connector_stroke_mm"])), **attrs)
        if edge.get("label"):
            width = min(35.0, max(8.0, builder.metrics.width(edge["label"], 7.5) + 3.0))
            label_x, label_y, moved, blocked = edge_label_position(
                builder, d, (label_x, label_y), width, nodes, {edge["from"], edge["to"]})
            if blocked:
                builder.fit_findings.append({
                    "object": f"edge-label-{edge['id']}", "status": "overlap",
                    "notes": ["connector label could not avoid every node box; check the rendered page"],
                    "declared_min_pt": 7.5, "used_pt": 7.5,
                    "box_mm": [round(width, 2), 4.8], "text_preview": edge["label"],
                })
            builder.rect(group, label_x - width / 2, label_y - 5.4, width, 4.6,
                         builder.theme["colors"]["background"], "none", opacity="0.95")
            builder.text(group, edge["label"], label_x - width / 2 + 1, label_y - 5.3, width - 2, 4.2,
                         size_pt=7.5, min_size_pt=7, color=color, align="center", valign="middle")
    for node in deferred_legends:
        group = builder.group(builder.layer(node.get("layer", "annotations")), f"node-{node['id']}",
                              data_node_id=node["id"], data_role=node.get("role", "annotation"),
                              data_source_refs=" ".join(node.get("source_refs", [])))
        render_legend(builder, spec, node, group, nodes)
        rendered_node_ids.add(node["id"])
    metadata = {"font_metric_backend": builder.metrics.backend, "rendered_node_ids": sorted(rendered_node_ids),
                "text_policy": builder.text_policy, "text_fit_findings": builder.fit_findings}
    return builder.serialize(), metadata


def backend_version(name: str) -> str:
    if name == "ga_render":
        return RENDERER_VERSION
    if name in {"builtin-pillow", "builtin-raster-pdf"}:
        try:
            import ga_raster
            return ga_raster.RASTER_VERSION
        except Exception:
            return "unknown"
    try:
        if name == "cairosvg":
            return importlib.metadata.version("cairosvg")
        command = {"rsvg-convert": ["rsvg-convert", "--version"], "inkscape": ["inkscape", "--version"],
                   "convert": ["convert", "-version"], "magick": ["magick", "-version"],
                   "pdftoppm": ["pdftoppm", "-v"]}.get(name)
        if command:
            result = subprocess.run(command, capture_output=True, text=True, timeout=15, errors="replace")
            return (result.stdout or result.stderr).splitlines()[0]
    except Exception:
        pass
    return "unknown"


def imagemagick_command() -> str | None:
    """Return a verified ImageMagick entry point.

    `shutil.which("convert")` also matches the Windows FAT-to-NTFS `convert.exe`,
    which would be invoked with ImageMagick arguments. The version banner is the
    only reliable discriminator, so it is always checked.
    """
    for name in ("magick", "convert"):
        executable = shutil.which(name)
        if not executable:
            continue
        try:
            result = subprocess.run([executable, "-version"], capture_output=True, text=True,
                                    timeout=15, errors="replace")
            banner = f"{result.stdout}\n{result.stderr}"
            if "ImageMagick" in banner:
                return name
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def export_files(svg_path: Path, output_base: Path, formats: list[str], dpi: int,
                 width_mm: float, height_mm: float) -> tuple[list[dict], list[dict]]:
    width_px, height_px = round(width_mm / 25.4 * dpi), round(height_mm / 25.4 * dpi)
    records, failures = [], []
    image_magick = {"name": None, "resolved": False}
    details_by_format: dict[str, dict] = {}

    def record(fmt: str, backend: str):
        path = output_base.with_suffix("." + fmt)
        entry = {"format": fmt, "path": str(path), "backend": backend,
                 "backend_version": backend_version(backend), "width_px": width_px if fmt == "png" else None,
                 "height_px": height_px if fmt == "png" else None, "dpi": dpi if fmt == "png" else None}
        if fmt in details_by_format:
            entry["render_details"] = details_by_format[fmt]
        records.append(entry)

    def builtin_png() -> dict:
        import ga_raster
        detail = ga_raster.svg_to_png(svg_path, output_base.with_suffix(".png"), width_px, height_px)
        target = output_base.with_suffix(".png")
        if not target.is_file() or target.stat().st_size == 0:
            raise RenderError("Built-in rasterizer produced no PNG")
        return detail

    for fmt in formats:
        if fmt == "svg":
            record("svg", "ga_render")
            continue
        destination = output_base.with_suffix("." + fmt)
        errors = []
        try:
            import cairosvg
            if fmt == "pdf":
                cairosvg.svg2pdf(url=str(svg_path), write_to=str(destination))
            else:
                cairosvg.svg2png(url=str(svg_path), write_to=str(destination), output_width=width_px, output_height=height_px)
            if destination.stat().st_size == 0: raise RenderError("Empty CairoSVG output")
            record(fmt, "cairosvg"); continue
        except ImportError:
            errors.append("cairosvg: not installed")
        except Exception as exc:
            errors.append(f"cairosvg: {exc}")
        if shutil.which("rsvg-convert"):
            try:
                command = ["rsvg-convert", "-f", fmt, "-o", str(destination)]
                if fmt == "png": command += ["-w", str(width_px), "-h", str(height_px)]
                command.append(str(svg_path))
                subprocess.run(command, check=True, capture_output=True, text=True, timeout=120, errors="replace")
                if destination.stat().st_size == 0: raise RenderError("Empty rsvg-convert output")
                record(fmt, "rsvg-convert"); continue
            except Exception as exc:
                errors.append(f"rsvg-convert: {exc}")
        if shutil.which("inkscape"):
            try:
                command = ["inkscape", str(svg_path), f"--export-type={fmt}", f"--export-filename={destination}"]
                if fmt == "png": command += [f"--export-width={width_px}", f"--export-height={height_px}"]
                subprocess.run(command, check=True, capture_output=True, text=True, timeout=120, errors="replace")
                if destination.stat().st_size == 0: raise RenderError("Empty Inkscape output")
                record(fmt, "inkscape"); continue
            except Exception as exc:
                errors.append(f"inkscape: {exc}")
        if not image_magick["resolved"]:
            image_magick["name"] = imagemagick_command()
            image_magick["resolved"] = True
        if image_magick["name"]:
            try:
                prefix = [image_magick["name"]]
                if image_magick["name"] == "magick":
                    prefix = ["magick"]
                command = prefix + ["-background", "white"]
                if fmt == "png": command += ["-density", str(dpi), str(svg_path), "-resize", f"{width_px}x{height_px}!", str(destination)]
                else: command += ["-density", str(dpi), str(svg_path), str(destination)]
                subprocess.run(command, check=True, capture_output=True, text=True, timeout=120, errors="replace")
                if destination.stat().st_size == 0: raise RenderError("Empty ImageMagick output")
                record(fmt, image_magick["name"]); continue
            except Exception as exc:
                errors.append(f"imagemagick: {exc}")
        if fmt == "png" and output_base.with_suffix(".pdf").is_file() and shutil.which("pdftoppm"):
            try:
                temporary_base = output_base.with_name(output_base.name + "-from-pdf")
                subprocess.run(["pdftoppm", "-png", "-singlefile", "-r", str(dpi), str(output_base.with_suffix('.pdf')), str(temporary_base)],
                               check=True, capture_output=True, text=True, timeout=120, errors="replace")
                os.replace(temporary_base.with_suffix(".png"), destination)
                record(fmt, "pdftoppm"); continue
            except Exception as exc:
                errors.append(f"pdftoppm: {exc}")
        # Dependency-light fallback: render the final SVG itself with Pillow, then
        # wrap that raster into a one-page PDF. Without this step a container that
        # ships no SVG engine could only ever report `partial`.
        try:
            if fmt == "png":
                details_by_format["png"] = builtin_png()
                record("png", "builtin-pillow"); continue
            if fmt == "pdf":
                import ga_raster
                png_path = output_base.with_suffix(".png")
                if not png_path.is_file():
                    try:
                        builtin_png()
                    except Exception as exc:
                        errors.append(f"builtin-pillow: {exc}")
                if png_path.is_file():
                    details_by_format["pdf"] = ga_raster.png_to_pdf(png_path, destination, width_mm, height_mm)
                    if destination.stat().st_size == 0: raise RenderError("Empty built-in PDF output")
                    record("pdf", "builtin-raster-pdf"); continue
        except Exception as exc:
            errors.append(f"builtin: {exc}")
        failures.append({"format": fmt, "errors": errors or ["no exporter available"]})
    return records, failures


def build_source_map(spec: dict, spec_path: Path, source_root: str | None) -> dict:
    sources = {}
    for source_id, source in spec.get("sources", {}).items():
        entry = copy.deepcopy(source)
        path = resolve_resource(source.get("path", ""), spec_path, source_root)
        entry["resolved_path"] = str(path)
        entry["sha256"] = sha256_file(path) if path.is_file() else None
        entry["file_status"] = "available" if path.is_file() else "missing"
        sources[source_id] = entry
    objects = {}
    for node in spec.get("nodes", []):
        objects[f"node:{node['id']}"] = {"source_refs": node.get("source_refs", []), "role": node.get("role"),
                                          "entity_id": node.get("entity_id"), "uncertainty_refs": node.get("uncertainty_refs", [])}
        if node.get("measurement_ref"):
            objects[f"node:{node['id']}"]["measurement_ref"] = node["measurement_ref"]
    for edge in spec.get("edges", []):
        objects[f"edge:{edge['id']}"] = {"source_refs": edge.get("source_refs", []), "relation": edge.get("relation"),
                                          "from": edge.get("from"), "to": edge.get("to"), "certainty": edge.get("certainty", "asserted")}
    return {"schema_version": "1.0", "sources": sources, "objects": objects,
            "requirements": spec.get("requirements", []), "uncertainties": spec.get("uncertainties", []),
            "changes": spec.get("changes", []),
            "human_scientific_review": "not-recorded"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--basename", default="graphical_abstract")
    parser.add_argument("--source-root")
    parser.add_argument("--theme", default=str(Path(__file__).resolve().parent.parent / "assets" / "theme.json"))
    parser.add_argument("--formats", help="Comma-separated svg,png,pdf; defaults to spec export.formats or all")
    parser.add_argument("--dpi", type=int, help="PNG resolution; defaults to spec/theme")
    parser.add_argument("--strict-text", action="store_true",
                        help="Fail on unresolvable text overflow instead of shrinking/wrapping/truncating with a recorded warning")
    args = parser.parse_args()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    spec_path = Path(args.spec).resolve()
    try:
        spec = load_json(spec_path)
        theme = deep_merge(load_json(args.theme), spec.get("theme", {}))
        formats = args.formats.split(",") if args.formats else spec.get("export", {}).get("formats", ["svg", "png", "pdf"])
        formats = list(dict.fromkeys(fmt.strip() for fmt in formats))
        if not formats or any(fmt not in {"svg", "png", "pdf"} for fmt in formats):
            raise RenderError("Formats must be a non-empty subset of svg,png,pdf")
        # Export PDF before PNG so pdftoppm can serve as a real PNG fallback.
        formats = [fmt for fmt in ("svg", "pdf", "png") if fmt in formats]
        dpi = args.dpi or int(spec.get("export", {}).get("png_dpi", theme["png_dpi"]))
        if dpi < 72: raise RenderError("PNG DPI must be at least 72")
        svg_text, render_metadata = render_svg(spec, theme, spec_path, args.source_root,
                                               text_policy="strict" if args.strict_text else "fit")
        svg_path = output_dir / f"{args.basename}.svg"
        atomic_write_text(svg_path, svg_text)
        atomic_write_text(output_dir / f"{args.basename}.spec.json", canonical_json(spec))
        source_map = build_source_map(spec, spec_path, args.source_root)
        atomic_write_text(output_dir / "source_map.json", canonical_json(source_map))
        records, failures = export_files(svg_path, output_dir / args.basename, formats, dpi,
                                         float(spec["canvas"]["width_mm"]), float(spec["canvas"]["height_mm"]))
        provenance = {
            "schema_version": "1.0", "renderer": "ga_render", "renderer_version": RENDERER_VERSION,
            "created_utc": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
            "platform": platform.platform(), "font_metric_backend": render_metadata["font_metric_backend"],
            "text_policy": render_metadata["text_policy"],
            "text_fit_findings": render_metadata["text_fit_findings"],
            "spec_sha256": sha256_file(spec_path), "sources": {key: {"sha256": value["sha256"], "file_status": value["file_status"]}
                                                                 for key, value in source_map["sources"].items()},
            "exports": records, "export_failures": failures,
            "uncertainties": spec.get("uncertainties", []), "changes": spec.get("changes", []),
            "human_scientific_review": "not-recorded",
        }
        for record in records:
            path = Path(record["path"])
            record["sha256"] = sha256_file(path)
            record["bytes"] = path.stat().st_size
        atomic_write_text(output_dir / "provenance.json", canonical_json(provenance))
        print(json.dumps({"status": "partial" if failures else "rendered", "svg": str(svg_path),
                          "exports": records, "export_failures": failures}, ensure_ascii=False))
        if failures:
            raise ExportError("One or more requested exports failed; see provenance.json")
        return 0
    except Exception as exc:
        print(f"ga_render: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
