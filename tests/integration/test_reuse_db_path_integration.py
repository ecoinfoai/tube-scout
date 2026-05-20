"""Integration test for spec 020 F-4 — post-ingest DB auto-recognition.

Verifies that after spec 017 ingest has landed a v4 SQLite at
``data/<alias>/02_analyze/content/content_reuse.db`` (the authoritative
path established by Clarifications Q3), invoking the spec 019 reuse
analyze command requires *no manual setup* — no symlinks, no path
flags — to find that DB (FR-012, Story 2 acceptance scenario 1).

The fixture leans on ``tests/fixtures/spec020/v4_after_spec018.db``
which is the canonical post-spec-018 state (one row each in
``_schema_version`` for spec-011 / 013 / 017 / 018).

References:
    specs/020-cross-spec-integration-closure/spec.md FR-012, FR-013,
        Story 2 acceptance scenarios 1-3.
    tests/fixtures/spec020/build_v4_fixtures.py — fixture builder.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Final

import pytest

from tube_scout.cli.reuse import _resolve_paths

_SPEC020_FIXTURE_DIR: Final[Path] = (
    Path(__file__).resolve().parents[1] / "fixtures" / "spec020"
)
_AUTHORITATIVE_FIXTURE: Final[Path] = (
    _SPEC020_FIXTURE_DIR / "v4_after_spec018.db"
)


@pytest.fixture()
def ingested_department(tmp_path: Path) -> tuple[Path, str]:
    """Place the v4_after_spec018 fixture at the authoritative path.

    Simulates the state on disk immediately after a successful spec 017
    ``tube-scout collect ingest`` run: the SQLite v4 database lives at
    ``data/<alias>/02_analyze/content/content_reuse.db`` and a spec 011
    embedding parquet sits at ``data/<alias>/02_analyze/reuse/
    embeddings.parquet``.

    Args:
        tmp_path: Pytest-supplied temporary root used as the data dir.

    Returns:
        ``(data_dir, alias)`` ready to feed into :func:`_resolve_paths`.
    """
    assert _AUTHORITATIVE_FIXTURE.exists(), (
        f"missing spec 020 fixture: {_AUTHORITATIVE_FIXTURE}"
    )

    alias = "samplech"
    dept = tmp_path / alias
    content_dir = dept / "02_analyze" / "content"
    reuse_dir = dept / "02_analyze" / "reuse"
    content_dir.mkdir(parents=True)
    reuse_dir.mkdir(parents=True)

    db_dest = content_dir / "content_reuse.db"
    shutil.copy(_AUTHORITATIVE_FIXTURE, db_dest)
    # Spec 011 embedding parquet — content is irrelevant for path
    # resolution; the resolver only checks for existence.
    (reuse_dir / "embeddings.parquet").write_bytes(b"")

    return tmp_path, alias


class TestReuseAnalyzeFindsIngestedDb:
    """Story 2 acceptance — analyze auto-recognises ingest-loaded DB."""

    def test_resolve_paths_locates_authoritative_db(
        self, ingested_department: tuple[Path, str]
    ) -> None:
        """``_resolve_paths`` returns the authoritative DB without setup.

        Story 2 acceptance 1: "추가 셋업 없이 적재 DB 를 자동 인식".
        """
        data_dir, alias = ingested_department
        dept_dir, db_path, emb_path = _resolve_paths(data_dir, alias)

        assert dept_dir == data_dir / alias
        assert db_path == dept_dir / "02_analyze" / "content" / "content_reuse.db"
        assert db_path.exists()
        assert db_path.stat().st_size > 0, (
            "DB fixture should be non-empty after copy."
        )
        assert emb_path == dept_dir / "02_analyze" / "reuse" / "embeddings.parquet"
        assert emb_path.exists()

    def test_no_legacy_directory_created(
        self, ingested_department: tuple[Path, str]
    ) -> None:
        """``_resolve_paths`` must not synthesise the legacy DB directory.

        FR-013 + Clarifications Q3: the resolver MUST NOT create or rely
        on ``02_analyze/reuse/reuse.db``. The only directory the
        resolver may have created is the one already there for the
        embedding parquet.
        """
        data_dir, alias = ingested_department
        _resolve_paths(data_dir, alias)

        legacy_db = (
            data_dir / alias / "02_analyze" / "reuse" / "reuse.db"
        )
        assert not legacy_db.exists(), (
            f"legacy DB path must remain absent; found at {legacy_db}."
        )
