#!/usr/bin/env python3
"""One offline setup command: validate Python and create a standard-library-only venv."""
from __future__ import annotations

import json
import re
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    runtime = json.loads((ROOT / "runtime.json").read_text(encoding="utf-8"))
    match = re.fullmatch(r">=(\d+)\.(\d+),<(\d+)\.(\d+)", runtime["python"])
    if not match:
        print("Invalid runtime.json Python range", file=sys.stderr)
        return 1
    minimum = tuple(map(int, match.groups()[:2]))
    maximum = tuple(map(int, match.groups()[2:]))
    current = sys.version_info[:2]
    if not minimum <= current < maximum:
        print(f"Python {runtime['python']} is required; found {sys.version.split()[0]}", file=sys.stderr)
        return 1
    try:
        import sqlite3
        import xml.etree.ElementTree
        import zoneinfo
    except ImportError as exc:
        print(f"Required standard-library module is unavailable: {exc}", file=sys.stderr)
        return 1
    target = ROOT / ".venv"
    if not (target / "pyvenv.cfg").exists():
        venv.EnvBuilder(with_pip=False).create(target)
    if runtime.get("dependencies"):
        print("This project declares dependencies but setup.py is stdlib-only; update setup.py before using them.", file=sys.stderr)
        return 1
    print(f"Python {sys.version.split()[0]} OK; SQLite {sqlite3.sqlite_version} OK")
    print("Environment ready: .venv (no pip or external packages required)")
    command = "python" if sys.platform == "win32" else "python3"
    print(f"Run: {command} main.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
