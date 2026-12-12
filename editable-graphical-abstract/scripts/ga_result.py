#!/usr/bin/env python3
"""Write result.json without losing the case's original output_contract or case_id."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys

from ga_render import atomic_write_text, canonical_json, load_json, sha256_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="Original /input/case.json")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--draft", help="Optional additive result fields prepared by the agent")
    parser.add_argument("--basename", default="graphical_abstract")
    parser.add_argument("--status", choices=["complete", "partial", "failed"])
    args = parser.parse_args()
    try:
        case = load_json(args.case)
        if "case_id" not in case:
            raise ValueError("Original case.json has no top-level case_id; inspect the actual contract instead of guessing")
        if "output_contract" not in case:
            raise ValueError("Original case.json has no top-level output_contract; inspect the actual contract instead of guessing")
        draft = load_json(args.draft) if args.draft else {}
        result = copy.deepcopy(draft)
        contract_notes = list(result.get("contract_notes", []))
        if "case_id" in result and result["case_id"] != case["case_id"]:
            contract_notes.append("Draft case_id was replaced by the original case_id")
        if "output_contract" in result and result["output_contract"] != case["output_contract"]:
            contract_notes.append("Draft output_contract was replaced by the complete original output_contract")
        result["case_id"] = copy.deepcopy(case["case_id"])
        result["output_contract"] = copy.deepcopy(case["output_contract"])
        output_dir = Path(args.output_dir).resolve()
        qa_path = output_dir / "qa_report.json"
        qa = load_json(qa_path) if qa_path.is_file() else None
        status = args.status or result.get("status", "partial")
        if status == "complete":
            if not qa:
                raise ValueError("complete status requires qa_report.json")
            if qa.get("overall_status") == "fail":
                raise ValueError("complete status is inconsistent with failed automated QA")
            review = qa.get("review_state", {})
            scientific_status = review.get("scientific", {}).get("status", "not-recorded") if isinstance(review.get("scientific"), dict) else "not-recorded"
            visual_status = review.get("visual", {}).get("status", "not-recorded") if isinstance(review.get("visual"), dict) else "not-recorded"
            if scientific_status not in {"passed", "passed-with-limitations"} or visual_status not in {"passed", "passed-with-limitations"}:
                raise ValueError("complete status requires recorded scientific and rendered-visual review; otherwise use partial")
            if not (output_dir / f"{args.basename}.svg").is_file():
                raise ValueError("complete status requires the editable SVG")
        result["status"] = status
        artifacts = []
        for path in sorted(output_dir.rglob("*"), key=lambda item: item.relative_to(output_dir).as_posix()):
            if not path.is_file() or path.name == "result.json" or path.is_symlink():
                continue
            artifacts.append({"name": path.relative_to(output_dir).as_posix(), "bytes": path.stat().st_size, "sha256": sha256_file(path)})
        result["artifacts"] = artifacts
        spec_path = output_dir / f"{args.basename}.spec.json"
        if spec_path.is_file():
            spec = load_json(spec_path)
            result["uncertainties"] = copy.deepcopy(spec.get("uncertainties", []))
            result["changes"] = copy.deepcopy(spec.get("changes", []))
        if (output_dir / "source_map.json").is_file():
            result["source_map"] = "source_map.json"
        if (output_dir / "provenance.json").is_file():
            result["provenance"] = "provenance.json"
        if qa:
            result["qa"] = {
                "report": "qa_report.json", "overall_status": qa.get("overall_status"),
                "source_support_status": qa.get("source_support_status"),
                "review_state": qa.get("review_state"),
            }
        result["contract_notes"] = contract_notes
        result["scientific_verification"] = result.get("scientific_verification", "not-human-verified")
        destination = output_dir / "result.json"
        atomic_write_text(destination, canonical_json(result))
        with open(destination, encoding="utf-8") as handle:
            verified = json.load(handle)
        assert verified["case_id"] == case["case_id"]
        assert verified["output_contract"] == case["output_contract"]
        print(json.dumps({"status": status, "result": str(destination), "artifacts": len(artifacts),
                          "output_contract_preserved": True}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"ga_result: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
