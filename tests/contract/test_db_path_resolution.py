"""Contract test for spec 020 F-4 — authoritative reuse DB path.

Verifies that :func:`tube_scout.cli.reuse._resolve_paths` returns the
single authoritative SQLite path ``data/<alias>/02_analyze/content/
content_reuse.db`` (Clarifications Q3, FR-012, FR-013) and never falls
back to the legacy ``02_analyze/reuse/reuse.db`` location.

The companion checks also enforce that the absence-of-DB error message
names a *real* CLI command (Story 2 acceptance scenario 2 +
cross_spec_migration.contract.md scenario E).

References:
    specs/020-cross-spec-integration-closure/spec.md Clarifications Q3
        (옵션 A — `02_analyze/content/content_reuse.db` 한 권위 경로).
    specs/020-cross-spec-integration-closure/spec.md Story 2 acceptance
        scenarios 1-3, FR-012, FR-013.
    specs/020-cross-spec-integration-closure/contracts/
        cross_spec_migration.contract.md scenario E.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer


def _make_dept(tmp_path: Path, alias: str) -> Path:
    """Create the alias directory under ``tmp_path`` and return it.

    Args:
        tmp_path: Pytest-provided temporary root.
        alias: Department alias (subdirectory under ``tmp_path``).

    Returns:
        Absolute path to ``tmp_path/<alias>/`` after creation.
    """
    dept = tmp_path / alias
    dept.mkdir(parents=True, exist_ok=True)
    return dept


class TestResolvePathsAuthoritativeDb:
    """Authoritative DB path selection under :func:`_resolve_paths`."""

    def test_authoritative_db_path_is_content_dir(
        self, tmp_path: Path
    ) -> None:
        """``_resolve_paths`` returns the authoritative ``content/`` path.

        Given a department with both the authoritative DB at
        ``02_analyze/content/content_reuse.db`` and the embedding parquet
        at the spec 011 baseline ``02_analyze/reuse/embeddings.parquet``,
        the resolver must return both unchanged (FR-013, Story 2 scenario 1).
        """
        from tube_scout.cli.reuse import _resolve_paths

        alias = "nursing"
        dept = _make_dept(tmp_path, alias)
        content_dir = dept / "02_analyze" / "content"
        reuse_dir = dept / "02_analyze" / "reuse"
        content_dir.mkdir(parents=True)
        reuse_dir.mkdir(parents=True)
        (content_dir / "content_reuse.db").write_bytes(b"")
        (reuse_dir / "embeddings.parquet").write_bytes(b"")

        dept_dir, db_path, emb_path = _resolve_paths(tmp_path, alias)

        assert dept_dir == dept
        assert db_path == content_dir / "content_reuse.db"
        assert emb_path == reuse_dir / "embeddings.parquet"

    def test_db_absent_error_names_real_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Missing DB raises ``typer.Exit`` with a hint to a real command.

        FR-012 + Story 2 acceptance scenario 2: the failure message must
        name *어느 선행 명령* (which prior command) the operator should
        run. The contract surface validated here is the literal token
        ``tube-scout collect ingest`` (cross_spec_migration.contract.md
        scenario E).
        """
        from tube_scout.cli.reuse import _resolve_paths

        alias = "nursing"
        dept = _make_dept(tmp_path, alias)
        reuse_dir = dept / "02_analyze" / "reuse"
        reuse_dir.mkdir(parents=True)
        (reuse_dir / "embeddings.parquet").write_bytes(b"")

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_paths(tmp_path, alias)

        assert exc_info.value.exit_code == 2
        captured = capsys.readouterr()
        assert "tube-scout collect ingest" in captured.err, (
            "absence-of-DB error must reference the real "
            "`tube-scout collect ingest` command (FR-012, US3)."
        )
        # The authoritative path should appear so operators can locate
        # where the ingest is expected to land.
        assert "02_analyze/content/content_reuse.db" in captured.err

    def test_legacy_path_not_searched(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Legacy ``02_analyze/reuse/reuse.db`` is not a fallback.

        FR-013 + Clarifications Q3 "한 권위 경로 단일": even when the
        legacy file exists, it must not be honored — the resolver fails
        fast and demands the authoritative location.
        """
        from tube_scout.cli.reuse import _resolve_paths

        alias = "nursing"
        dept = _make_dept(tmp_path, alias)
        legacy_dir = dept / "02_analyze" / "reuse"
        legacy_dir.mkdir(parents=True)
        # Only the legacy path is populated.
        (legacy_dir / "reuse.db").write_bytes(b"")
        (legacy_dir / "embeddings.parquet").write_bytes(b"")

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_paths(tmp_path, alias)
        assert exc_info.value.exit_code == 2
        captured = capsys.readouterr()
        assert "02_analyze/content/content_reuse.db" in captured.err

    def test_embedding_absent_error_names_real_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Missing embedding parquet hint points at ``tube-scout content embed``.

        US3 (F-2 baseline): the error message must surface the real
        embedding command added in commit ``8c267fa``.
        """
        from tube_scout.cli.reuse import _resolve_paths

        alias = "nursing"
        dept = _make_dept(tmp_path, alias)
        content_dir = dept / "02_analyze" / "content"
        content_dir.mkdir(parents=True)
        (content_dir / "content_reuse.db").write_bytes(b"")

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_paths(tmp_path, alias)
        assert exc_info.value.exit_code == 2
        captured = capsys.readouterr()
        assert "tube-scout content embed" in captured.err

    def test_missing_department_dir_fails_fast(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Unknown alias is rejected before any path probing.

        Boundary check from cli-commands.md §2: the resolver must fail
        with a clear English message *before* it tries to stat any
        downstream file (Constitution Principle II, fail-fast).
        """
        from tube_scout.cli.reuse import _resolve_paths

        with pytest.raises(typer.Exit) as exc_info:
            _resolve_paths(tmp_path, "no_such_alias")
        assert exc_info.value.exit_code == 2
        captured = capsys.readouterr()
        assert "no_such_alias" in captured.err
