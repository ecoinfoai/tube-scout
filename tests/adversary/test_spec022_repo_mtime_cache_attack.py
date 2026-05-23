"""Adversary — RepoMtimeCacheAttack (spec 022 T024 F4).

Motivation
----------
``DepartmentsRepo`` caches rows by ``stat().st_mtime_ns``. The cache
short-circuits the JSON parse when the file mtime is unchanged. Two
attacks:

  1. **mtime-collision attack**: an operator rewrites the file but the
     filesystem returns the SAME mtime (some FS resolutions are
     coarser — e.g. FAT32 has 2-sec granularity). The cache would
     serve stale data. The current implementation is vulnerable to
     this by design; the test documents the gap so a future spec can
     decide whether to add a content hash.
  2. **Adapter idempotency**: calling ``list_all()`` twice in a row
     must return identical results — spec 020 rows hydrate to the same
     ``Department`` instances each time. A regression in the adapter
     (e.g. accidentally mutating the input dict on first pass) would
     surface here.
  3. **File rewrite invalidates cache**: a real mtime bump (the common
     case) must invalidate the cache so a fresh parse runs.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest


@pytest.fixture
def repo_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("TUBE_SCOUT_TOKENS_DIR", raising=False)
    return tmp_path / "departments.json"


def test_adapter_is_idempotent_across_repeated_reads(repo_path: Path) -> None:
    """Two list_all() calls must return identical Department instances.

    Risks: if ``_adapt_row`` mutates its input ``entry`` dict, the
    second read would see a slightly different shape and miss the
    spec-008 detection branch.
    """
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    spec020_row = {
        "alias": "physiology",
        "display_name": "물리치료과",
        "channel_id": "UCabcdefghijklmnopqrstuv",
        "secret_env_var": "TUBE_SCOUT_PHYSIOLOGY_SECRET",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    repo_path.write_text(
        json.dumps({"departments": [spec020_row]}), encoding="utf-8"
    )

    repo = departments_repo.DepartmentsRepo()
    rows_a = repo.list_all()
    rows_b = repo.list_all()
    # Cache hit on the second call — but the visible result must be
    # identical.
    assert len(rows_a) == len(rows_b) == 1
    assert rows_a[0].alias == rows_b[0].alias == "physiology"
    assert rows_a[0].registered_at == rows_b[0].registered_at
    assert rows_a[0].channel_id_env is None
    assert rows_b[0].channel_id_env is None


def test_file_rewrite_with_fresh_mtime_invalidates_cache(repo_path: Path) -> None:
    """A real on-disk rewrite (bumped mtime) must invalidate the cache."""
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    row1 = {
        "alias": "nursing",
        "display_name": "간호학과",
        "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
        "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
        "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
        "registered_at": now_iso,
    }
    repo_path.write_text(
        json.dumps({"departments": [row1]}), encoding="utf-8"
    )
    repo = departments_repo.DepartmentsRepo()
    rows_a = repo.list_all()
    assert len(rows_a) == 1

    # Sleep a hair to make mtime tick on filesystems with coarse
    # resolution (most modern ext4 / btrfs is ns, but xfs sometimes
    # rounds to ms).
    time.sleep(0.01)
    row2 = dict(row1, alias="physiology", display_name="물리치료과")
    repo_path.write_text(
        json.dumps({"departments": [row1, row2]}), encoding="utf-8"
    )
    # Force-bump mtime to be sure.
    bumped = repo_path.stat().st_mtime_ns + 1_000_000
    os.utime(repo_path, ns=(bumped, bumped))

    rows_b = repo.list_all()
    assert len(rows_b) == 2, (
        f"file rewrite must invalidate the mtime cache; "
        f"got {len(rows_b)} rows after rewrite"
    )


def test_empty_departments_array_returns_empty_list_not_crash(repo_path: Path) -> None:
    """A file with ``{"departments": []}`` must yield zero rows, not
    a crash."""
    from tube_scout.web.repo import departments_repo

    repo_path.write_text(
        json.dumps({"departments": []}), encoding="utf-8"
    )

    repo = departments_repo.DepartmentsRepo()
    assert repo.list_all() == []


def test_top_level_flat_list_format_is_accepted(repo_path: Path) -> None:
    """The legacy ``[{...}, {...}]`` flat-list format (no ``departments`` wrapper)
    must also be supported per ``_load_from_disk``."""
    from tube_scout.web.repo import departments_repo

    now_iso = datetime.now(UTC).isoformat()
    spec008_row = {
        "alias": "nursing",
        "display_name": "Test",
        "channel_id_env": "TUBE_SCOUT_CHANNEL_ID_NURSING",
        "client_secret_env": "TUBE_SCOUT_CLIENT_SECRET_NURSING",
        "api_key_env": "TUBE_SCOUT_API_KEY_NURSING",
        "registered_at": now_iso,
    }
    # Direct list at top level — no "departments" key.
    repo_path.write_text(json.dumps([spec008_row]), encoding="utf-8")

    repo = departments_repo.DepartmentsRepo()
    rows = repo.list_all()
    assert len(rows) == 1
    assert rows[0].alias == "nursing"
