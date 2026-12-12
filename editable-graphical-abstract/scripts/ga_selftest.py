#!/usr/bin/env python3
"""Run the synthetic example and verify that targeted scientific/layout mutations fail."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from ga_render import atomic_write_text, canonical_json


def run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=300)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Optional selftest_report.json destination")
    args = parser.parse_args()
    skill_root = Path(__file__).resolve().parent.parent
    scripts = skill_root / "scripts"
    example = skill_root / "examples" / "synthetic"
    renderer, validator = scripts / "ga_render.py", scripts / "ga_validate.py"
    tests = []
    try:
        with tempfile.TemporaryDirectory(prefix="ga-selftest-") as temporary:
            root = Path(temporary)
            output = root / "valid"
            base_spec = json.loads((example / "spec.json").read_text(encoding="utf-8"))
            base_spec["export"]["formats"] = ["svg"]
            base_path = root / "base.json"
            base_path.write_text(canonical_json(base_spec), encoding="utf-8")
            # Relative source paths resolve from the original example directory,
            # so source-root is explicit for copied mutation specifications.
            rendered = run([sys.executable, str(renderer), "--spec", str(example / "spec.json"),
                            "--output-dir", str(output), "--formats", "svg"])
            valid_render = {"name": "valid-example-renders", "passed": rendered.returncode == 0,
                            "stdout": rendered.stdout[-1000:], "stderr": rendered.stderr[-1000:]}
            tests.append(valid_render)
            if rendered.returncode:
                raise RuntimeError("Valid example did not render; mutation tests would be uninformative")
            checked = run([sys.executable, str(validator), "--spec", str(example / "spec.json"),
                           "--output-dir", str(output), "--formats", "svg"])
            tests.append({"name": "valid-example-passes-qa", "passed": checked.returncode == 0,
                          "stdout": checked.stdout[-1000:], "stderr": checked.stderr[-1000:]})
            if checked.returncode:
                raise RuntimeError("Valid example did not pass QA; mutation tests would be uninformative")

            biology_example = skill_root / "examples" / "synthetic-biology"
            biology_output = root / "biology"
            biology_render = run([sys.executable, str(renderer), "--spec", str(biology_example / "spec.json"),
                                  "--output-dir", str(biology_output), "--formats", "svg"])
            biology_check = run([sys.executable, str(validator), "--spec", str(biology_example / "spec.json"),
                                 "--output-dir", str(biology_output), "--formats", "svg"])
            biology_svg = (biology_output / "graphical_abstract.svg").read_text(encoding="utf-8") if (biology_output / "graphical_abstract.svg").is_file() else ""
            tests.append({"name": "second-domain-missing-data-and-line-chart", "passed": biology_render.returncode == 0 and biology_check.returncode == 0 and 'data-full-text="NA"' in biology_svg,
                          "render_stderr": biology_render.stderr[-1000:], "qa_stdout": biology_check.stdout[-1000:]})

            heatmap_spec = copy.deepcopy(base_spec)
            heatmap_chart = next(item for item in heatmap_spec["nodes"] if item["id"] == "efficiency-chart")
            retained = {key: copy.deepcopy(value) for key, value in heatmap_chart.items() if key in {"id", "type", "role", "entity_id", "source_refs", "x", "y", "w", "h"}}
            retained.update({"chart_type": "heatmap", "rows": ["Device"], "columns": ["Control", "Interface"],
                             "values": [[{"measurement_ref": {"source": "S1", "id": "m-control"}}, {"measurement_ref": {"source": "S1", "id": "m-interface"}}]],
                             "unit": "%", "show_values": True})
            heatmap_spec["nodes"][[node["id"] for node in heatmap_spec["nodes"]].index("efficiency-chart")] = retained
            heatmap_path = root / "heatmap.json"
            heatmap_path.write_text(canonical_json(heatmap_spec), encoding="utf-8")
            heatmap_output = root / "heatmap"
            heatmap_render = run([sys.executable, str(renderer), "--spec", str(heatmap_path), "--source-root", str(example),
                                  "--output-dir", str(heatmap_output), "--formats", "svg"])
            heatmap_check = run([sys.executable, str(validator), "--spec", str(heatmap_path), "--source-root", str(example),
                                 "--output-dir", str(heatmap_output), "--formats", "svg"])
            tests.append({"name": "heatmap-measurement-mapping", "passed": heatmap_render.returncode == 0 and heatmap_check.returncode == 0,
                          "render_stderr": heatmap_render.stderr[-1000:], "qa_stdout": heatmap_check.stdout[-1000:]})

            scatter_spec = json.loads((biology_example / "spec.json").read_text(encoding="utf-8"))
            scatter_spec["export"]["formats"] = ["svg"]
            scatter_chart = next(item for item in scatter_spec["nodes"] if item["id"] == "response-chart")
            scatter_chart["chart_type"] = "scatter"
            scatter_path = root / "scatter.json"
            scatter_path.write_text(canonical_json(scatter_spec), encoding="utf-8")
            scatter_output = root / "scatter"
            scatter_render = run([sys.executable, str(renderer), "--spec", str(scatter_path), "--source-root", str(biology_example),
                                  "--output-dir", str(scatter_output), "--formats", "svg"])
            scatter_check = run([sys.executable, str(validator), "--spec", str(scatter_path), "--source-root", str(biology_example),
                                 "--output-dir", str(scatter_output), "--formats", "svg"])
            tests.append({"name": "scatter-and-missing-x-position", "passed": scatter_render.returncode == 0 and scatter_check.returncode == 0,
                          "render_stderr": scatter_render.stderr[-1000:], "qa_stdout": scatter_check.stdout[-1000:]})

            try:
                from PIL import Image, ImageDraw
                image_path = root / "synthetic-micrograph.png"
                synthetic_image = Image.new("RGB", (200, 100), "white")
                draw = ImageDraw.Draw(synthetic_image)
                draw.ellipse((45, 20, 145, 80), fill="#56B4E9", outline="#17202A", width=3)
                synthetic_image.save(image_path)
                image_spec = copy.deepcopy(base_spec)
                image_spec["sources"]["S-image"] = {"path": str(image_path), "kind": "image", "locator": "Full synthetic test image",
                                                     "excerpt": "Synthetic generated test image", "entities": [{"id": "recombination", "label": "synthetic particle"}],
                                                     "measurements": {"scale": {"value": 20, "unit": "µm", "conditions": "synthetic calibration"}}}
                image_node = next(item for item in image_spec["nodes"] if item["id"] == "recombination-icon")
                replacement = {key: copy.deepcopy(value) for key, value in image_node.items() if key in {"id", "role", "entity_id", "x", "y", "w", "h", "label"}}
                replacement.update({"type": "image", "source_refs": ["S1", "S-image"], "path": str(image_path),
                                    "requires_scale_bar": True, "scale_bar": {"measurement_ref": {"source": "S-image", "id": "scale"}, "source_pixel_length": 50}})
                image_spec["nodes"][[node["id"] for node in image_spec["nodes"]].index("recombination-icon")] = replacement
                image_spec_path = root / "image-scale.json"
                image_spec_path.write_text(canonical_json(image_spec), encoding="utf-8")
                image_output = root / "image-scale"
                image_render = run([sys.executable, str(renderer), "--spec", str(image_spec_path), "--source-root", str(example),
                                    "--output-dir", str(image_output), "--formats", "svg"])
                image_check = run([sys.executable, str(validator), "--spec", str(image_spec_path), "--source-root", str(example),
                                   "--output-dir", str(image_output), "--formats", "svg"])
                image_passed = image_render.returncode == 0 and image_check.returncode == 0
                image_details = image_render.stderr[-1000:] + image_check.stdout[-1000:]
            except ImportError:
                image_passed, image_details = True, "Pillow unavailable; image test explicitly skipped"
            tests.append({"name": "source-image-and-calibrated-scale-bar", "passed": image_passed, "details": image_details})

            mutations = []
            reversed_edge = copy.deepcopy(base_spec)
            edge = next(item for item in reversed_edge["edges"] if item["id"] == "method-to-result")
            edge["from"], edge["to"] = edge["to"], edge["from"]
            mutations.append(("reversed-causal-edge", reversed_edge, "edge.method-to-result.assertion"))

            wrong_value = copy.deepcopy(base_spec)
            wrong_value["nodes"] = copy.deepcopy(base_spec["nodes"])
            chart = next(item for item in wrong_value["nodes"] if item["id"] == "efficiency-chart")
            chart["series"][0]["points"][0]["y"] = 99.9
            mutations.append(("chart-value-disagrees-with-source", wrong_value, "chart.efficiency-chart.s0.p0.value-match"))

            wrong_unit = copy.deepcopy(base_spec)
            chart = next(item for item in wrong_unit["nodes"] if item["id"] == "efficiency-chart")
            chart["y_unit"] = "fraction"
            mutations.append(("mixed-unit-mapping", wrong_unit, "chart.efficiency-chart.units"))

            changed_claim = copy.deepcopy(base_spec)
            question = next(item for item in changed_claim["nodes"] if item["id"] == "question-text")
            question["text"] = "The interface layer eliminates every loss mechanism"
            mutations.append(("unsupported-narrative-edit", changed_claim, "node.question-text.claim-text"))

            overflow = copy.deepcopy(base_spec)
            question = next(item for item in overflow["nodes"] if item["id"] == "question-text")
            question["text"] = "An extraordinarily long unsupported question " * 20
            question["font_size_pt"] = 14
            question["min_font_size_pt"] = 14
            mutations.append(("unresolvable-text-overflow", overflow, "layout.question-text"))

            unlinked = copy.deepcopy(base_spec)
            method = next(item for item in unlinked["nodes"] if item["id"] == "method-label")
            method["source_refs"] = []
            mutations.append(("missing-entity-evidence", unlinked, "node.method-label.sources"))

            for name, specification, expected_check in mutations:
                path = root / f"{name}.json"
                path.write_text(canonical_json(specification), encoding="utf-8")
                result = run([sys.executable, str(validator), "--spec", str(path), "--source-root", str(example),
                              "--output-dir", str(output), "--formats", "svg"])
                report = json.loads((output / "qa_report.json").read_text(encoding="utf-8"))
                failed_ids = {check["id"] for check in report["checks"] if check["status"] == "fail"}
                passed = result.returncode != 0 and expected_check in failed_ids
                tests.append({"name": name, "passed": passed, "expected_check": expected_check,
                              "observed_failed_checks": sorted(failed_ids)})

            missing_preview = copy.deepcopy(base_spec)
            missing_preview["export"]["formats"] = ["svg", "png"]
            path = root / "missing-preview.json"
            path.write_text(canonical_json(missing_preview), encoding="utf-8")
            result = run([sys.executable, str(validator), "--spec", str(path), "--source-root", str(example),
                          "--output-dir", str(output), "--formats", "svg,png"])
            report = json.loads((output / "qa_report.json").read_text(encoding="utf-8"))
            failed_ids = {check["id"] for check in report["checks"] if check["status"] == "fail"}
            tests.append({"name": "missing-real-preview", "passed": result.returncode != 0 and "export.png.exists" in failed_ids,
                          "expected_check": "export.png.exists", "observed_failed_checks": sorted(failed_ids)})

            replay = run([sys.executable, str(scripts / "ga_replay.py"), "--spec", str(example / "spec.json"),
                          "--formats", "svg", "--output", str(root / "replay.json")])
            replay_report = json.loads((root / "replay.json").read_text(encoding="utf-8"))
            tests.append({"name": "repeat-run-determinism", "passed": replay.returncode == 0 and replay_report.get("status") == "pass",
                          "details": replay_report})

            result_json = run([sys.executable, str(scripts / "ga_result.py"), "--case", str(example / "case.json"),
                               "--draft", str(example / "result_draft.json"), "--output-dir", str(output), "--status", "partial"])
            contract_ok = False
            if result_json.returncode == 0:
                original = json.loads((example / "case.json").read_text(encoding="utf-8"))
                written = json.loads((output / "result.json").read_text(encoding="utf-8"))
                contract_ok = written["case_id"] == original["case_id"] and written["output_contract"] == original["output_contract"]
            tests.append({"name": "original-result-contract-preserved", "passed": contract_ok,
                          "stdout": result_json.stdout[-1000:], "stderr": result_json.stderr[-1000:]})
    except Exception as exc:
        tests.append({"name": "selftest-harness", "passed": False, "error": f"{type(exc).__name__}: {exc}"})
    report = {"schema_version": "1.0", "status": "pass" if tests and all(test["passed"] for test in tests) else "fail",
              "passed": sum(test["passed"] for test in tests), "total": len(tests), "tests": tests,
              "note": "Synthetic development tests only; no official case, baseline, score, or human scientific validation is claimed."}
    if args.output:
        atomic_write_text(args.output, canonical_json(report))
    print(canonical_json(report), end="")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
