#!/usr/bin/env python3
"""Validate structure, evidence links, layout, and real exports of a graphical abstract."""
from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from ga_render import (
    RELATIONS, TEXT_ROLES, RENDERER_VERSION, SVG_NS, FontMetrics, RenderError,
    canonical_json, format_number, load_json, node_bbox, resolve_resource,
    resolve_series, sha256_file, source_measurement, atomic_write_text,
)


class QA:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, check_id: str, status: str, message: str, severity: str = "error", **extra):
        if status not in {"pass", "fail", "warn", "not-run", "info"}:
            raise ValueError(status)
        item = {"id": check_id, "status": status, "severity": severity, "message": message}
        item.update(extra)
        self.checks.append(item)

    def require(self, condition: bool, check_id: str, message: str, **extra):
        self.add(check_id, "pass" if condition else "fail", message, **extra)
        return condition

    @property
    def errors(self):
        return [c for c in self.checks if c["status"] == "fail" and c["severity"] == "error"]

    @property
    def warnings(self):
        return [c for c in self.checks if c["status"] in {"fail", "warn"} and c["severity"] == "warning"]


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def luminance(color: str) -> float:
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color or ""):
        return 1.0
    channels = []
    for index in (1, 3, 5):
        value = int(color[index:index + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(first: str, second: str) -> float:
    a, b = luminance(first), luminance(second)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def number_appears(value: float, excerpt: str) -> bool:
    if value is None:
        return True
    candidates = []
    for token in re.findall(r"(?<![A-Za-z0-9_])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", excerpt):
        try:
            candidates.append(float(token))
        except ValueError:
            pass
    tolerance = max(1e-9, abs(float(value)) * 1e-9)
    return any(abs(candidate - float(value)) <= tolerance for candidate in candidates)


def read_source_excerpt(path: Path, kind: str) -> tuple[str | None, str]:
    if not path.is_file():
        return None, "missing"
    if kind == "image":
        return None, "visual-source-requires-manual-review"
    if path.suffix.lower() == ".pdf" or kind == "pdf":
        executable = shutil.which("pdftotext")
        if not executable:
            return None, "pdf-extractor-unavailable"
        try:
            result = subprocess.run([executable, "-layout", str(path), "-"], check=True,
                                    capture_output=True, text=True, timeout=60)
            return result.stdout, "pdftotext"
        except Exception:
            return None, "pdf-extraction-failed"
    try:
        return path.read_text(encoding="utf-8"), "utf-8"
    except (UnicodeDecodeError, OSError):
        return None, "source-not-readable-as-text"


def validate_sources(spec: dict, spec_path: Path, source_root: str | None, qa: QA) -> dict:
    sources = spec.get("sources", {})
    qa.require(isinstance(sources, dict) and bool(sources), "sources.present", "At least one evidence source is declared")
    excerpts = {}
    for source_id, source in sources.items():
        path = resolve_resource(source.get("path", ""), spec_path, source_root)
        qa.require(bool(source.get("locator")) and bool(source.get("excerpt")), f"source.{source_id}.locator",
                   "Source has a precise locator and supporting excerpt", object_id=source_id)
        exists = path.is_file()
        qa.require(exists, f"source.{source_id}.file", f"Source file is available: {path}", object_id=source_id)
        if not exists:
            continue
        content, method = read_source_excerpt(path, source.get("kind", "text"))
        excerpts[source_id] = content
        if content is None:
            qa.add(f"source.{source_id}.excerpt", "not-run",
                   f"Excerpt was not machine-checked ({method}); inspect the original source", severity="warning")
        else:
            matched = normalize_text(source.get("excerpt", "")) in normalize_text(content)
            plain_text_source = method == "utf-8"
            qa.add(f"source.{source_id}.excerpt", "pass" if matched else "fail" if plain_text_source else "warn",
                   f"Excerpt search used {method}; match={matched}. PDF/layout extraction may require manual region review",
                   severity="error" if plain_text_source else "warning", object_id=source_id)
        for measurement_id, measurement in source.get("measurements", {}).items():
            value = measurement.get("value")
            if value is None:
                qa.add(f"measurement.{source_id}.{measurement_id}", "info", "Value is explicitly unreported; no numeric mark may be invented")
                continue
            valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            qa.require(valid, f"measurement.{source_id}.{measurement_id}.numeric", "Measurement value is finite numeric")
            qa.require("unit" in measurement, f"measurement.{source_id}.{measurement_id}.unit",
                       "Measurement declares a unit, including an explicit unitless label where appropriate")
            if content is not None and valid:
                qa.require(number_appears(value, source.get("excerpt", "")), f"measurement.{source_id}.{measurement_id}.value-in-excerpt",
                           f"Value {format_number(value)} occurs in the declared source excerpt")
                unit = str(measurement.get("unit", "")).strip()
                if unit and unit.lower() not in {"unitless", "a.u.", "arb. units"}:
                    unit_match = normalize_text(unit).lower() in normalize_text(source.get("excerpt", "")).lower()
                    plain_text_source = method == "utf-8"
                    qa.add(f"measurement.{source_id}.{measurement_id}.unit-in-excerpt",
                           "pass" if unit_match else "fail" if plain_text_source else "warn",
                           f"Declared unit {unit!r} occurs in the supporting excerpt: {unit_match}",
                           severity="error" if plain_text_source else "warning")
    return excerpts


def validate_story_and_objects(spec: dict, qa: QA) -> None:
    nodes = {node.get("id"): node for node in spec.get("nodes", [])}
    sources = spec.get("sources", {})
    for role in ("question", "method", "result", "conclusion"):
        part = spec.get("story", {}).get(role, {})
        ids = part.get("node_ids", [])
        refs = part.get("source_refs", [])
        qa.require(bool(ids), f"story.{role}.visible", f"{role} maps to at least one visible node")
        qa.require(bool(refs) and all(ref in sources for ref in refs), f"story.{role}.evidence",
                   f"{role} has valid source references")
        for node_id in ids:
            node = nodes.get(node_id)
            qa.require(bool(node), f"story.{role}.{node_id}.exists", "Story node exists")
            if node:
                qa.require(node.get("role") == role, f"story.{role}.{node_id}.role", "Story role and visible node role agree")
    for requirement in spec.get("requirements", []):
        for node_id in requirement.get("node_ids", []):
            qa.require(node_id in nodes, f"requirement.{requirement.get('id')}.{node_id}",
                       requirement.get("description", "Case requirement maps to a visible object"))
    for node in spec.get("nodes", []):
        node_id = node.get("id", "<missing>")
        refs = node.get("source_refs", [])
        decorative = node.get("decorative", False) or node.get("role") == "decoration" or node.get("type") == "legend"
        if not decorative:
            qa.require(bool(refs), f"node.{node_id}.sources", "Scientific object has evidence references")
        qa.require(all(ref in sources for ref in refs), f"node.{node_id}.source-refs-valid", "All source references resolve")
        entity_id = node.get("entity_id")
        if entity_id and not decorative:
            supported = any(entity_id in {entity.get("id") for entity in sources[ref].get("entities", [])}
                            for ref in refs if ref in sources)
            qa.require(supported, f"node.{node_id}.entity-support",
                       f"Entity {entity_id!r} occurs in at least one referenced source entity list")
        if node.get("type") == "text" and node.get("role") in TEXT_ROLES:
            claim_ref = node.get("claim_ref", {})
            claim_source = sources.get(claim_ref.get("source"), {})
            claim = claim_source.get("claims", {}).get(claim_ref.get("id"), {})
            qa.require(bool(claim), f"node.{node_id}.claim-reference",
                       "Narrative text resolves to a structured source claim")
            if claim:
                qa.require(node.get("text", "") == claim.get("display_text"), f"node.{node_id}.claim-text",
                           "Visible narrative text matches the reviewed display_text in its claim record")
                statement = normalize_text(claim.get("statement", ""))
                qa.require(bool(statement) and statement in normalize_text(claim_source.get("excerpt", "")),
                           f"node.{node_id}.claim-statement",
                           "Claim record's supporting statement occurs in the declared source excerpt")
                qualifier = str(claim.get("qualifier", ""))
                if re.search(r"uncertain|hypothes|proposed|possible|may|might|不确定|假设|可能", qualifier, re.I):
                    qa.require(bool(node.get("uncertainty_refs")), f"node.{node_id}.claim-qualifier",
                               "Qualified narrative claim retains uncertainty_refs")
    node_ids = set(nodes)
    edge_ids = set()
    for edge in spec.get("edges", []):
        edge_id = edge.get("id", "<missing>")
        qa.require(edge_id not in edge_ids, f"edge.{edge_id}.unique", "Edge ID is unique")
        edge_ids.add(edge_id)
        qa.require(edge.get("relation") in RELATIONS, f"edge.{edge_id}.relation", "Relation uses the controlled vocabulary")
        source_node, target_node = nodes.get(edge.get("from")), nodes.get(edge.get("to"))
        qa.require(bool(source_node and target_node), f"edge.{edge_id}.endpoints", "Both relation endpoints exist")
        refs = edge.get("source_refs", [])
        qa.require(bool(refs) and all(ref in sources for ref in refs), f"edge.{edge_id}.sources", "Relation has valid evidence references")
        if not source_node or not target_node or not refs:
            continue
        subject, object_ = source_node.get("entity_id"), target_node.get("entity_id")
        triples = [(assertion.get("subject"), assertion.get("predicate"), assertion.get("object"))
                   for ref in refs if ref in sources for assertion in sources[ref].get("assertions", [])]
        expected = (subject, edge.get("relation"), object_)
        qa.require(expected in triples, f"edge.{edge_id}.assertion",
                   f"Rendered edge exactly matches source assertion {expected!r}",
                   actual=expected, available_assertions=triples)
        if edge.get("certainty", "asserted") == "asserted":
            qualifiers = " ".join(str(assertion.get("qualifier", "")) for ref in refs if ref in sources
                                  for assertion in sources[ref].get("assertions", [])
                                  if (assertion.get("subject"), assertion.get("predicate"), assertion.get("object")) == expected)
            if re.search(r"uncertain|hypothes|proposed|possible|may|might|不确定|假设|可能", qualifiers, re.I):
                qa.add(f"edge.{edge_id}.certainty", "fail",
                       "Source assertion is qualified but the edge is rendered as asserted; use uncertain styling and a qualifier")


def validate_measurements(spec: dict, qa: QA) -> None:
    for node in spec.get("nodes", []):
        node_id = node.get("id", "<missing>")
        if node.get("type") == "metric":
            try:
                source, measurement, measurement_id = source_measurement(spec, node.get("measurement_ref"))
                qa.add(f"metric.{node_id}.reference", "pass", "Metric resolves to a source measurement")
                if measurement.get("value") is None:
                    qa.require("Not reported" in node.get("missing_text", "Not reported"), f"metric.{node_id}.missing",
                               "Missing metric is labeled Not reported rather than replaced")
            except RenderError as exc:
                qa.add(f"metric.{node_id}.reference", "fail", str(exc))
        if node.get("type") != "chart":
            if node.get("type") == "image" and node.get("requires_scale_bar"):
                qa.require(bool(node.get("scale_bar")), f"image.{node_id}.scale-bar", "Required calibrated scale bar is present")
            if node.get("type") == "image" and node.get("scale_bar"):
                try:
                    _, measurement, _ = source_measurement(spec, node["scale_bar"].get("measurement_ref"))
                    qa.require(measurement.get("value") is not None and bool(measurement.get("unit")),
                               f"image.{node_id}.scale-bar-measurement", "Scale bar has a reported value and unit")
                    qa.require(float(node["scale_bar"].get("source_pixel_length", 0)) > 0,
                               f"image.{node_id}.scale-bar-calibration", "Scale bar has source-pixel calibration")
                except (RenderError, ValueError, TypeError) as exc:
                    qa.add(f"image.{node_id}.scale-bar", "fail", str(exc))
            continue
        if node.get("chart_type") == "heatmap":
            for row_index, row in enumerate(node.get("values", [])):
                for column_index, cell in enumerate(row):
                    if isinstance(cell, dict) and cell.get("measurement_ref"):
                        try:
                            source_measurement(spec, cell["measurement_ref"])
                        except RenderError as exc:
                            qa.add(f"heatmap.{node_id}.{row_index}.{column_index}", "fail", str(exc))
                    elif cell is not None and not node.get("allow_unlinked_data", False):
                        qa.add(f"heatmap.{node_id}.{row_index}.{column_index}", "fail",
                               "Numeric heatmap cell lacks a measurement_ref")
            continue
        try:
            series = resolve_series(spec, node)
        except RenderError as exc:
            qa.add(f"chart.{node_id}.series", "fail", str(exc))
            continue
        units = set()
        for series_index, item in enumerate(series):
            for point_index, point in enumerate(item.get("points", [])):
                prefix = f"chart.{node_id}.s{series_index}.p{point_index}"
                reference = point.get("measurement_ref")
                if not reference and not node.get("allow_unlinked_data", False):
                    qa.add(prefix + ".reference", "fail", "Data point lacks a source measurement_ref")
                    continue
                if reference:
                    try:
                        _, measurement, _ = source_measurement(spec, reference)
                        original = spec["nodes"][[n.get("id") for n in spec["nodes"]].index(node_id)]["series"][series_index]["points"][point_index]
                        if "y" in original:
                            qa.require(original["y"] == measurement.get("value"), prefix + ".value-match",
                                       "Explicit chart value equals the source measurement")
                        if "x" in original and measurement.get("x") is not None:
                            qa.require(str(original["x"]) == str(measurement["x"]), prefix + ".category-match",
                                       "Chart category/x value equals the source measurement")
                        if measurement.get("unit"):
                            units.add(measurement["unit"])
                        if (point.get("error_low") is not None or point.get("error_high") is not None):
                            qa.require(bool(measurement.get("error_type") or node.get("error_type")), prefix + ".error-definition",
                                       "Error bars define SD/SE/CI or another interval meaning")
                    except RenderError as exc:
                        qa.add(prefix + ".reference", "fail", str(exc))
        if node.get("y_unit"):
            units.add(node["y_unit"])
        qa.require(len(units) <= 1, f"chart.{node_id}.units", f"All plotted values share one y unit; found {sorted(units)}")
        if node.get("chart_type") == "bar" and (node.get("y_min") is not None or node.get("y_max") is not None):
            qa.require(float(node.get("y_min", 0)) <= 0 <= float(node.get("y_max", 0)), f"chart.{node_id}.zero-baseline",
                       "Bar chart explicit limits include zero")


def validate_layout(spec: dict, theme: dict, qa: QA) -> dict:
    canvas = spec["canvas"]
    width, height = float(canvas["width_mm"]), float(canvas["height_mm"])
    margin = float(canvas.get("margin_mm", 0))
    metrics = FontMetrics(theme["font_family"])
    minimum_font = float("inf")
    nodes = spec.get("nodes", [])
    for node in nodes:
        node_id = node.get("id", "<missing>")
        try:
            x, y, w, h = node_bbox(node)
            inside = x >= 0 and y >= 0 and x + w <= width + 1e-6 and y + h <= height + 1e-6
            qa.require(inside, f"layout.{node_id}.canvas", "Object bounding box lies inside the canvas")
            if margin and not node.get("allow_margin_violation", False):
                within_margin = x >= margin and y >= margin and x + w <= width - margin and y + h <= height - margin
                qa.add(f"layout.{node_id}.margin", "pass" if within_margin else "warn",
                       "Object respects the declared safe margin" if within_margin else "Object enters the declared safe margin", severity="warning")
            for key in ("font_size_pt", "min_font_size_pt"):
                if node.get(key) is not None:
                    minimum_font = min(minimum_font, float(node[key]))
            text = node.get("text")
            if node.get("type") == "metric":
                text = node.get("label", "metric")
            if text:
                padding = float(node.get("padding_mm", theme["padding_mm"] if node.get("fill", "none") != "none" else 0.3))
                box_w, box_h = max(0.1, w - 2 * padding), max(0.1, h - 2 * padding)
                declared = float(node.get("font_size_pt", theme["font_size_pt"]["body"]))
                declared_min = float(node.get("min_font_size_pt", theme["font_size_pt"]["minimum"]))
                layout = metrics.layout(text, box_w, box_h, declared, declared_min,
                                        float(theme["line_height"]), bool(node.get("bold", False)),
                                        policy="strict")
                minimum_font = min(minimum_font, layout["font_size_pt"])
                qa.add(f"layout.{node_id}.text", "pass", "Text fits using " + metrics.backend)
            if text:
                fitted = metrics.layout(text, max(0.1, w - 2 * padding), max(0.1, h - 2 * padding),
                                        declared, declared_min, float(theme["line_height"]),
                                        bool(node.get("bold", False)), policy="fit")
                fit = fitted.get("fit", {})
                status = fit.get("status")
                if status in {"truncated", "overflow"}:
                    qa.add(f"layout.{node_id}.truncation", "fail",
                           "Rendered text would be truncated: " + "; ".join(fit.get("notes", [])),
                           object_id=node_id)
                elif status in {"below-minimum", "hard-break"}:
                    qa.add(f"layout.{node_id}.readability", "warn",
                           "Rendered text needed " + status + ": " + "; ".join(fit.get("notes", [])),
                           severity="warning", object_id=node_id)
        except (RenderError, ValueError, TypeError) as exc:
            qa.add(f"layout.{node_id}", "fail", str(exc))
    text_nodes = [n for n in nodes if n.get("type") in {"text", "metric"} and not n.get("allow_overlap", False)]
    for index, first in enumerate(text_nodes):
        a = node_bbox(first)
        for second in text_nodes[index + 1:]:
            if second["id"] in first.get("allow_overlap_with", []) or first["id"] in second.get("allow_overlap_with", []):
                continue
            b = node_bbox(second)
            overlap_w = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
            overlap_h = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
            area = overlap_w * overlap_h
            if area > 0.5:
                qa.add(f"layout.overlap.{first['id']}.{second['id']}", "warn",
                       f"Text containers overlap by {area:.2f} mm²; inspect the rendered page", severity="warning")
    background = canvas.get("background", theme["colors"]["background"])
    for node in nodes:
        if node.get("type") not in {"text", "metric"}:
            continue
        foreground = node.get("color", theme["colors"]["ink"])
        fill = node.get("fill", "none")
        ratio = contrast(foreground, background if fill in {"none", "transparent"} else fill)
        qa.add(f"contrast.{node['id']}", "pass" if ratio >= 4.5 else "warn",
               f"Text/background contrast screen = {ratio:.2f}:1 (not an accessibility certification)", severity="warning")
    return {"font_metric_backend": metrics.backend, "minimum_declared_or_computed_font_pt": None if math.isinf(minimum_font) else minimum_font}


def validate_svg(svg_path: Path, spec: dict, qa: QA) -> dict:
    if not svg_path.is_file():
        qa.add("export.svg.exists", "fail", f"Editable SVG not found: {svg_path}")
        return {}
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
        view_box = [float(value) for value in root.get("viewBox", "").split()]
        expected = [0, 0, float(spec["canvas"]["width_mm"]) * 10, float(spec["canvas"]["height_mm"]) * 10]
        qa.require(len(view_box) == 4 and all(abs(a - b) < 0.02 for a, b in zip(view_box, expected)),
                   "export.svg.canvas", "SVG viewBox preserves the requested canvas")
        qa.require(root.get("width") == f"{float(spec['canvas']['width_mm']):g}mm" and
                   root.get("height") == f"{float(spec['canvas']['height_mm']):g}mm",
                   "export.svg.physical-size", "SVG physical width and height match the contract values")
        texts = root.findall(f".//{{{SVG_NS}}}text")
        qa.require(bool(texts), "export.svg.editable-text", "SVG contains native editable text elements")
        layers = root.findall(f".//{{{SVG_NS}}}g[@{{http://www.inkscape.org/namespaces/inkscape}}groupmode='layer']")
        qa.require(bool(layers), "export.svg.layers", "SVG contains named Inkscape-compatible layers")
        ids = [element.get("id") for element in root.iter() if element.get("id")]
        qa.require(len(ids) == len(set(ids)), "export.svg.unique-ids", "All SVG object IDs are unique")
        images = root.findall(f".//{{{SVG_NS}}}image")
        allowed_images = sum(1 for node in spec.get("nodes", []) if node.get("type") == "image")
        qa.require(len(images) == allowed_images, "export.svg.raster-policy",
                   "Only declared source-backed raster image objects are embedded; no whole-page screenshot")
        sizes = []
        for text in texts:
            if text.get("font-size"):
                sizes.append(float(text.get("font-size")) / 10 * 72 / 25.4)
        return {"text_elements": len(texts), "layer_count": len(layers), "image_objects": len(images),
                "minimum_svg_font_pt": min(sizes) if sizes else None}
    except (ET.ParseError, ValueError) as exc:
        qa.add("export.svg.parse", "fail", f"SVG is not well formed: {exc}")
        return {}


def validate_png(path: Path, expected_size: tuple[int, int] | None, qa: QA) -> dict:
    if not path.is_file():
        qa.add("export.png.exists", "fail", f"Real PNG preview not found: {path}")
        return {}
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as image:
            image.load()
            size = image.size
            extrema = image.convert("RGB").getextrema()
            nonblank = any(low != high for low, high in extrema)
            stat = ImageStat.Stat(image.convert("L"))
            qa.require(nonblank, "export.png.nonblank", "PNG contains visible tonal variation")
            if expected_size:
                qa.require(size == expected_size, "export.png.dimensions",
                           f"PNG dimensions {size} match requested {expected_size}")
            return {"width_px": size[0], "height_px": size[1], "mode": image.mode,
                    "mean_luminance": stat.mean[0]}
    except ImportError:
        header = path.read_bytes()[:24]
        valid = header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24
        qa.require(valid, "export.png.magic", "PNG signature is valid; pixel inspection requires Pillow")
        if valid:
            return {"width_px": int.from_bytes(header[16:20], "big"), "height_px": int.from_bytes(header[20:24], "big")}
    except Exception as exc:
        qa.add("export.png.decode", "fail", f"PNG cannot be decoded: {exc}")
    return {}


def validate_pdf(path: Path, spec: dict, qa: QA) -> dict:
    if not path.is_file():
        qa.add("export.pdf.exists", "fail", f"Real PDF export not found: {path}")
        return {}
    try:
        if not path.read_bytes()[:5] == b"%PDF-":
            qa.add("export.pdf.magic", "fail", "File does not have a PDF signature")
            return {}
    except OSError as exc:
        qa.add("export.pdf.read", "fail", str(exc)); return {}
    info = {}
    try:
        import ga_raster
        parsed = ga_raster.pdf_media_box(path)
        if parsed:
            box_w_pt, box_h_pt, pages = parsed
            actual_mm = (box_w_pt * 25.4 / 72, box_h_pt * 25.4 / 72)
            expected_mm = (float(spec["canvas"]["width_mm"]), float(spec["canvas"]["height_mm"]))
            qa.require(pages == 1, "export.pdf.single-page", f"PDF page count is {pages}")
            qa.require(all(abs(a - b) < 0.8 for a, b in zip(actual_mm, expected_mm)), "export.pdf.page-size",
                       f"PDF page size {tuple(round(v, 1) for v in actual_mm)} mm matches requested "
                       f"{tuple(round(v, 1) for v in expected_mm)} mm (parsed MediaBox)")
            info["Pages"], info["Page size"] = str(pages), f"{box_w_pt:.2f} x {box_h_pt:.2f} pts"
    except Exception as exc:
        qa.add("export.pdf.self-parse", "warn", f"Internal PDF geometry parse failed: {exc}", severity="warning")
    if shutil.which("pdfinfo"):
        try:
            result = subprocess.run(["pdfinfo", str(path)], check=True, capture_output=True, text=True, timeout=30)
            for line in result.stdout.splitlines():
                if ":" in line:
                    key, value = line.split(":", 1); info[key.strip()] = value.strip()
            qa.require(info.get("Pages") == "1", "export.pdf.single-page", f"PDF page count is {info.get('Pages', 'unknown')}")
            match = re.search(r"([\d.]+)\s+x\s+([\d.]+)\s+pts", info.get("Page size", ""))
            if match:
                actual_mm = (float(match.group(1)) * 25.4 / 72, float(match.group(2)) * 25.4 / 72)
                expected_mm = (float(spec["canvas"]["width_mm"]), float(spec["canvas"]["height_mm"]))
                qa.require(all(abs(a - b) < 0.8 for a, b in zip(actual_mm, expected_mm)), "export.pdf.page-size",
                           f"PDF page size {actual_mm} mm matches requested {expected_mm} mm")
        except Exception as exc:
            qa.add("export.pdf.metadata", "warn", f"PDF metadata inspection failed: {exc}", severity="warning")
    else:
        if "Page size" in info:
            qa.add("export.pdf.metadata", "pass",
                   "pdfinfo is unavailable; page geometry came from the internal MediaBox parse")
        else:
            qa.add("export.pdf.metadata", "not-run",
                   "Neither pdfinfo nor the internal MediaBox parse could confirm page geometry", severity="warning")
    return info


def validate_provenance(output_dir: Path, qa: QA) -> dict:
    """Audit the provenance record: backend disclosure, hashes and text-fit deviations."""
    path = output_dir / "provenance.json"
    if not path.is_file():
        qa.add("provenance.present", "fail", f"provenance.json not found in {output_dir}")
        return {}
    try:
        provenance = load_json(path)
    except Exception as exc:
        qa.add("provenance.parse", "fail", f"provenance.json is not valid JSON: {exc}")
        return {}
    qa.add("provenance.present", "pass", "provenance.json records renderer, backends, hashes and changes")
    for record in provenance.get("exports", []):
        qa.add(f"export.{record.get('format')}.backend", "info",
               f"{record.get('format')} produced by {record.get('backend')} {record.get('backend_version', '')}".strip())
        recorded = record.get("sha256")
        target = Path(record.get("path", ""))
        if recorded and target.is_file():
            qa.require(sha256_file(target) == recorded, f"export.{record.get('format')}.hash",
                       "Recorded export hash still matches the file on disk")
    for failure in provenance.get("export_failures", []):
        qa.add(f"export.{failure.get('format')}.failed", "fail",
               f"Requested {failure.get('format')} export failed: {failure.get('errors')}")
    for finding in provenance.get("text_fit_findings", []):
        status = finding.get("status")
        detail = "; ".join(finding.get("notes", []))
        check = f"textfit.{finding.get('object')}"
        if status in {"truncated", "overflow"}:
            qa.add(check, "fail", f"Visible text was truncated or still overflows ({status}): {detail}")
        elif status == "omitted":
            qa.add(check, "warn", f"A numeric label was omitted rather than squeezed: {detail}", severity="warning")
        elif status == "below-minimum":
            qa.add(check, "warn", f"Text fell below the declared minimum size: {detail}", severity="warning")
        else:
            qa.add(check, "info", f"Text auto-fitted ({status}): {detail}")
    return provenance


def validate_result(output_dir: Path, qa: QA) -> dict:
    """Check that result.json keeps the case contract and lists the real artifacts."""
    path = output_dir / "result.json"
    if not path.is_file():
        qa.add("result.present", "info", "result.json has not been written yet; run ga_result.py after QA")
        return {}
    try:
        result = load_json(path)
    except Exception as exc:
        qa.add("result.parse", "fail", f"result.json is not valid JSON: {exc}")
        return {}
    qa.require("case_id" in result, "result.case-id", "result.json keeps the original case_id")
    qa.require(isinstance(result.get("output_contract"), dict) and bool(result.get("output_contract")),
               "result.output-contract", "result.json keeps a non-empty output_contract")
    qa.require(result.get("status") in {"complete", "partial", "failed"}, "result.status",
               f"result.json declares a valid status: {result.get('status')!r}")
    artifacts = result.get("artifacts", [])
    missing = [item.get("name") for item in artifacts if not (output_dir / item.get("name", "")).is_file()]
    qa.require(not missing, "result.artifacts", f"Every artifact listed in result.json exists; missing={missing}")
    return {"status": result.get("status"), "artifacts": len(artifacts)}


def make_markdown(report: dict) -> str:
    lines = ["# Graphical abstract QA report", "", f"Overall automated status: **{report['overall_status']}**", "",
             "This report separates automated checks from scientific and visual review. A passing structural check is not proof of scientific correctness.", "",
             "| Check | Status | Severity | Finding |", "| --- | --- | --- | --- |"]
    for check in report["checks"]:
        message = check["message"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {check['id']} | {check['status']} | {check['severity']} | {message} |")
    lines += ["", "## Review state", "", f"- Scientific review: {report['review_state']['scientific']}",
              f"- Rendered visual review: {report['review_state']['visual']}",
              "- Contrast values and font-metric checks are screening aids, not journal-compliance or accessibility certification.", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--basename", default="graphical_abstract")
    parser.add_argument("--source-root")
    parser.add_argument("--theme", default=str(Path(__file__).resolve().parent.parent / "assets" / "theme.json"))
    parser.add_argument("--formats", help="Requested comma-separated formats; defaults to spec export.formats or all")
    parser.add_argument("--dpi", type=int)
    parser.add_argument("--review", help="Optional JSON record of actual agent/human scientific and visual review")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as an unsuccessful QA run")
    args = parser.parse_args()
    output_dir = Path(args.output_dir).resolve()
    spec_path = Path(args.spec).resolve()
    qa = QA()
    metrics = {}
    try:
        spec = load_json(spec_path)
        from ga_render import deep_merge
        theme = deep_merge(load_json(args.theme), spec.get("theme", {}))
        validate_sources(spec, spec_path, args.source_root, qa)
        validate_story_and_objects(spec, qa)
        validate_measurements(spec, qa)
        metrics["layout"] = validate_layout(spec, theme, qa)
        metrics["svg"] = validate_svg(output_dir / f"{args.basename}.svg", spec, qa)
        formats = args.formats.split(",") if args.formats else spec.get("export", {}).get("formats", ["svg", "png", "pdf"])
        dpi = args.dpi or int(spec.get("export", {}).get("png_dpi", theme["png_dpi"]))
        expected_size = (round(float(spec["canvas"]["width_mm"]) / 25.4 * dpi),
                         round(float(spec["canvas"]["height_mm"]) / 25.4 * dpi))
        if "png" in formats:
            metrics["png"] = validate_png(output_dir / f"{args.basename}.png", expected_size, qa)
        if "pdf" in formats:
            metrics["pdf"] = validate_pdf(output_dir / f"{args.basename}.pdf", spec, qa)
        metrics["provenance"] = validate_provenance(output_dir, qa)
        metrics["result"] = validate_result(output_dir, qa)
    except Exception as exc:
        qa.add("qa.internal", "fail", f"QA could not complete: {type(exc).__name__}: {exc}")
        spec = {}
    review_state = {"scientific": {"status": "not-recorded"}, "visual": {"status": "not-recorded"}, "human_verified": False}
    if args.review:
        try:
            review = load_json(args.review)
            allowed = {"passed", "passed-with-limitations", "concerns", "not-recorded"}
            scientific = review.get("scientific", {"status": "not-recorded"})
            visual = review.get("visual", {"status": "not-recorded"})
            if scientific.get("status") not in allowed or visual.get("status") not in allowed:
                raise ValueError("Review status must be passed, passed-with-limitations, concerns, or not-recorded")
            reviewer_type = review.get("reviewer_type", "agent")
            human_verified = bool(review.get("human_verified", False))
            if reviewer_type not in {"agent", "human"}:
                raise ValueError("reviewer_type must be agent or human")
            if human_verified and reviewer_type != "human":
                raise ValueError("An agent review cannot set human_verified=true")
            for stage in (scientific, visual):
                if stage.get("status") != "not-recorded" and not stage.get("method"):
                    raise ValueError("A completed review stage must record its actual method")
            review_state = {"scientific": scientific, "visual": visual,
                            "reviewer_type": reviewer_type, "human_verified": human_verified,
                            "notes": review.get("notes", "")}
            qa.add("review.record", "pass", "Scientific/visual review states were read from the supplied review record")
        except Exception as exc:
            qa.add("review.record", "fail", f"Invalid review record: {exc}")
    strict_failure = args.strict and bool(qa.warnings)
    overall = "fail" if qa.errors or strict_failure else "pass-with-warnings" if qa.warnings else "pass"
    report = {
        "schema_version": "1.0", "validator_version": RENDERER_VERSION,
        "overall_status": overall, "structural_status": "fail" if qa.errors else "pass",
        "source_support_status": "machine-checks-failed" if any(c["id"].startswith(("source", "measurement", "edge", "chart", "metric")) for c in qa.errors) else "machine-checks-completed",
        "export_status": "fail" if any(c["id"].startswith("export") for c in qa.errors) else "checked-as-requested",
        "review_state": review_state,
        "error_count": len(qa.errors), "warning_count": len(qa.warnings), "strict": args.strict,
        "metrics": metrics, "checks": qa.checks,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(output_dir / "qa_report.json", canonical_json(report))
    atomic_write_text(output_dir / "qa_report.md", make_markdown(report))
    print(json.dumps({"overall_status": overall, "errors": len(qa.errors), "warnings": len(qa.warnings),
                      "report": str(output_dir / "qa_report.json")}, ensure_ascii=False))
    return 1 if overall == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
