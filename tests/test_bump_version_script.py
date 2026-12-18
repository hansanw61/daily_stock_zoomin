# -*- coding: utf-8 -*-
"""Tests for scripts/bump_version.py."""

import json
from pathlib import Path

import pytest

from scripts.bump_version import bump_version_file, compute_next_version, validate_version_format


def test_compute_next_version_preserves_padding() -> None:
    assert compute_next_version("0.1.00001") == "0.1.00002"
    assert compute_next_version("0.1.00121") == "0.1.00122"
    assert compute_next_version("0.1.99999") == "0.1.100000"


def test_validate_version_format_rejects_invalid_strings() -> None:
    with pytest.raises(ValueError):
        validate_version_format("0.1.121")
    with pytest.raises(ValueError):
        validate_version_format("v0.1.00121")
    with pytest.raises(ValueError):
        validate_version_format("invalid")


def test_bump_version_file_updates_current_and_prepends_history(tmp_path: Path) -> None:
    version_file = tmp_path / "versionHistory.json"
    version_file.write_text(
        json.dumps(
            {
                "currentVersion": "0.1.00121",
                "updatedAt": "2026-12-18",
                "note": "Initial note",
                "history": [
                    {
                        "version": "0.1.00121",
                        "date": "2026-12-18",
                        "note": "Initial note",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    updated = bump_version_file(
        version_file,
        note="新增某項功能",
        release_date="2026-12-19 09:30",
    )

    assert updated["currentVersion"] == "0.1.00122"
    assert updated["updatedAt"] == "2026-12-19 09:30"
    assert updated["note"] == "新增某項功能"
    assert [item["version"] for item in updated["history"]] == ["0.1.00122", "0.1.00121"]

    persisted = json.loads(version_file.read_text(encoding="utf-8"))
    assert persisted == updated

    default_ts = bump_version_file(version_file, note="預設時間格式驗證")
    assert len(default_ts["updatedAt"]) == 16  # YYYY-MM-DD HH:MM
    assert ":" in default_ts["updatedAt"]

    with pytest.raises(ValueError):
        bump_version_file(version_file, note="   ")
