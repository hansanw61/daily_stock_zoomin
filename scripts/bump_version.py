#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Version bump helper for Daily Stock Analysis.

Maintains `apps/dsa-web/src/data/versionHistory.json` using the `0.1.xxxxx`
zero-padded build/change numbering scheme.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VERSION_FILE = ROOT / "apps" / "dsa-web" / "src" / "data" / "versionHistory.json"
VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d{5,})$")


def validate_version_format(version: str) -> str:
    """Validate that *version* matches ``major.minor.xxxxx`` (at least 5 digits)."""
    cleaned = (version or "").strip()
    if not VERSION_PATTERN.match(cleaned):
        raise ValueError(
            f"Invalid version '{version}': expected format like '0.1.00121'"
        )
    return cleaned


def compute_next_version(current_version: str) -> str:
    """Increment the 3rd numeric segment while preserving zero-padding width."""
    validated = validate_version_format(current_version)
    match = VERSION_PATTERN.match(validated)
    assert match is not None
    major, minor, patch_str = match.groups()
    width = max(len(patch_str), 5)
    next_patch = int(patch_str) + 1
    return f"{major}.{minor}.{next_patch:0{width}d}"


def bump_version_file(
    path: Path = DEFAULT_VERSION_FILE,
    *,
    note: str,
    version: Optional[str] = None,
    release_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Update versionHistory.json with a new version entry and return the payload."""
    clean_note = (note or "").strip()
    if not clean_note:
        raise ValueError("Release note cannot be empty")

    payload: Dict[str, Any] = {}
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))

    if version is not None:
        next_version = validate_version_format(version)
    else:
        current = str(payload.get("currentVersion") or "0.1.00000")
        next_version = compute_next_version(current)

    effective_date = (release_date or "").strip() or datetime.now().strftime("%Y-%m-%d %H:%M")

    raw_history = payload.get("history")
    history: List[Dict[str, str]] = (
        [item for item in raw_history if isinstance(item, dict)]
        if isinstance(raw_history, list)
        else []
    )
    new_entry = {
        "version": next_version,
        "date": effective_date,
        "note": clean_note,
    }
    history.insert(0, new_entry)

    updated: Dict[str, Any] = {
        "currentVersion": next_version,
        "updatedAt": effective_date,
        "note": clean_note,
        "history": history,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return updated


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Bump DSA versionHistory.json")
    parser.add_argument("--note", required=True, help="Change description note")
    parser.add_argument("--version", default=None, help="Explicit version (e.g. 0.1.00122)")
    parser.add_argument("--date", default=None, help="Override timestamp (YYYY-MM-DD HH:MM)")
    parser.add_argument(
        "--file",
        default=str(DEFAULT_VERSION_FILE),
        help="Path to versionHistory.json",
    )
    args = parser.parse_args(argv)

    updated = bump_version_file(
        Path(args.file),
        note=args.note,
        version=args.version,
        release_date=args.date,
    )
    print(f"Bumped version to {updated['currentVersion']} ({updated['updatedAt']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
