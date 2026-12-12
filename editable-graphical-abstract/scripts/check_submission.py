#!/usr/bin/env python3
"""Check the competition's public text-package limits without uploading anything."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder")
    args = parser.parse_args()
    root = Path(args.folder).resolve()
    problems = []
    files = []
    total = 0
    sensitive = re.compile(r"(^|/)(\.env|id_rsa|credentials|secrets?|\.npmrc|\.ssh|\.aws)(/|\.|$)|\.(pem|key|p12|pfx)$", re.I)
    if not root.is_dir():
        print(f"FAIL: not a directory: {root}")
        return 1
    for directory, subdirs, names in os.walk(root, followlinks=False):
        for entry in subdirs + names:
            path = Path(directory) / entry
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                problems.append(f"symlink forbidden: {relative}")
            elif path.is_file():
                size = path.stat().st_size
                files.append(relative)
                total += size
                if size > 500_000:
                    problems.append(f"file exceeds 500000 bytes: {relative} ({size})")
                if sensitive.search(relative):
                    problems.append(f"possible credential/environment file: {relative}")
                try:
                    path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    problems.append(f"not UTF-8 text: {relative}")
                if "__pycache__" in path.parts or path.suffix == ".pyc":
                    problems.append(f"cache file forbidden: {relative}")
    if len(files) > 50:
        problems.append(f"too many files: {len(files)} > 50")
    if total > 2_000_000:
        problems.append(f"total size exceeds 2000000 bytes: {total}")
    if "SKILL.md" not in files:
        problems.append("root SKILL.md is missing")
    if "GITHUB_URL.txt" in files:
        lines = (root / "GITHUB_URL.txt").read_text(encoding="utf-8").splitlines()
        if not lines or not re.match(r"^https://github\.com/\S+", lines[0]):
            problems.append("GITHUB_URL.txt first line must be a GitHub HTTPS URL")
    print(f"Checked {len(files)} files, {total} bytes")
    if problems:
        print("FAIL")
        for problem in problems:
            print("- " + problem)
        return 1
    print("OK: conservative decimal local screen passed; official byte interpretation and acceptance remain subject to the CLI dry-run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
