#!/usr/bin/env python3
"""Run a specification twice and compare deterministic source and preview semantics."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from ga_render import atomic_write_text, canonical_json, sha256_file


def png_pixel_hash(path: Path) -> str | None:
    try:
        from PIL import Image
        with Image.open(path) as image:
            payload = image.convert("RGBA").tobytes()
            return hashlib.sha256(payload).hexdigest()
    except (ImportError, OSError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--source-root")
    parser.add_argument("--formats", default="svg")
    parser.add_argument("--output", help="Optional replay_report.json destination")
    args = parser.parse_args()
    renderer = Path(__file__).resolve().with_name("ga_render.py")
    report = {"schema_version": "1.0", "spec": str(Path(args.spec).resolve()), "formats": args.formats}
    try:
        with tempfile.TemporaryDirectory(prefix="ga-replay-") as temporary:
            roots = [Path(temporary) / "run-a", Path(temporary) / "run-b"]
            for root in roots:
                command = [sys.executable, str(renderer), "--spec", str(Path(args.spec).resolve()),
                           "--output-dir", str(root), "--formats", args.formats]
                if args.source_root:
                    command += ["--source-root", str(Path(args.source_root).resolve())]
                result = subprocess.run(command, capture_output=True, text=True, timeout=240)
                if result.returncode:
                    raise RuntimeError(f"Renderer failed in {root.name}: {result.stderr.strip()} {result.stdout.strip()}")
            svg_a, svg_b = roots[0] / "graphical_abstract.svg", roots[1] / "graphical_abstract.svg"
            report["svg_byte_identical"] = svg_a.read_bytes() == svg_b.read_bytes()
            report["svg_sha256"] = sha256_file(svg_a)
            spec_equal = (roots[0] / "graphical_abstract.spec.json").read_bytes() == (roots[1] / "graphical_abstract.spec.json").read_bytes()
            map_equal = (roots[0] / "source_map.json").read_bytes() == (roots[1] / "source_map.json").read_bytes()
            report["canonical_spec_identical"] = spec_equal
            report["source_map_identical"] = map_equal
            report["previews"] = {}
            if "png" in args.formats.split(","):
                first, second = png_pixel_hash(roots[0] / "graphical_abstract.png"), png_pixel_hash(roots[1] / "graphical_abstract.png")
                report["previews"]["png"] = {"pixel_hash_available": first is not None and second is not None,
                                               "pixel_identical": first == second if first and second else None}
            if "pdf" in args.formats.split(","):
                a, b = roots[0] / "graphical_abstract.pdf", roots[1] / "graphical_abstract.pdf"
                report["previews"]["pdf"] = {"both_exist": a.is_file() and b.is_file(),
                                               "byte_identical_not_required": True,
                                               "note": "PDF metadata may differ; inspect page geometry and rendered content separately"}
            report["status"] = "pass" if report["svg_byte_identical"] and spec_equal and map_equal else "fail"
    except Exception as exc:
        report["status"] = "fail"
        report["error"] = f"{type(exc).__name__}: {exc}"
    text = canonical_json(report)
    if args.output:
        atomic_write_text(args.output, text)
    print(text, end="")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
