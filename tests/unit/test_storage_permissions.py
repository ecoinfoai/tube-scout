"""2026-06-13 privacy audit C-1/H-1 regression tests.

C-1: files that hold PII / evaluation data (SQLite DBs, embeddings
Parquet, migration backups) must be created with mode 0600 regardless
of the operator's umask. Migration backups are additionally
Fernet-encrypted at rest (spec 025 FR-016).

H-1: migration backups keep only the newest copy — superseded
``.v*.bak`` files are pruned (data-retention-policy.md §5).
"""

import os
import stat
from pathlib import Path

import polars as pl
import pytest
from cryptography.fernet import Fernet

from tube_scout.storage.backup_crypto import is_encrypted
from tube_scout.storage.content_db import ContentDB
from tube_scout.storage.file_modes import SENSITIVE_FILE_MODE, restrict_file_mode
from tube_scout.storage.migrate import _write_encrypted_backup
from tube_scout.storage.parquet_store import write_parquet


@pytest.fixture(autouse=True)
def _permissive_umask():
    """Force a permissive umask so 0600 must come from the code, not luck."""
    old = os.umask(0o022)
    yield
    os.umask(old)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class TestRestrictFileMode:
    def test_sets_0600(self, tmp_path: Path) -> None:
        target = tmp_path / "f.txt"
        target.write_text("x")
        target.chmod(0o644)
        restrict_file_mode(target)
        assert _mode(target) == SENSITIVE_FILE_MODE

    def test_missing_file_is_ignored(self, tmp_path: Path) -> None:
        restrict_file_mode(tmp_path / "absent.txt")  # must not raise


class TestSensitiveFileCreation:
    def test_content_db_created_0600(self, tmp_path: Path) -> None:
        db_path = tmp_path / "content_reuse.db"
        ContentDB(db_path).close()
        assert _mode(db_path) == SENSITIVE_FILE_MODE

    def test_parquet_written_0600(self, tmp_path: Path) -> None:
        target = tmp_path / "embeddings.parquet"
        write_parquet(target, pl.DataFrame({"video_id": ["a"], "v": [1.0]}))
        assert _mode(target) == SENSITIVE_FILE_MODE


class TestMigrationBackupRetention:
    def _backup_path(self, db: Path, tag: str) -> Path:
        return db.with_suffix(db.suffix + f".{tag}.bak")

    def test_backup_created_encrypted_and_0600(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = Fernet.generate_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())
        db = tmp_path / "content_reuse.db"
        db.write_bytes(b"dbdata")
        backup = self._backup_path(db, "v8")
        _write_encrypted_backup(db, backup)
        # Encrypted at rest (spec 025 FR-016), 0600 (audit C-1), and it
        # decrypts back to the exact pre-migration bytes.
        assert is_encrypted(backup) is True
        assert _mode(backup) == SENSITIVE_FILE_MODE
        assert Fernet(key).decrypt(backup.read_bytes()) == b"dbdata"

    def test_superseded_backups_pruned(self, tmp_path: Path) -> None:
        db = tmp_path / "content_reuse.db"
        db.write_bytes(b"dbdata")
        for tag in ("v4", "v5", "v6"):
            self._backup_path(db, tag).write_bytes(b"old")
        _write_encrypted_backup(db, self._backup_path(db, "v7"))
        remaining = sorted(p.name for p in tmp_path.glob("*.bak"))
        assert remaining == ["content_reuse.db.v7.bak"]

    def test_unrelated_files_untouched(self, tmp_path: Path) -> None:
        db = tmp_path / "content_reuse.db"
        db.write_bytes(b"dbdata")
        other_db_bak = tmp_path / "other.db.v4.bak"
        other_db_bak.write_bytes(b"other")
        notes = tmp_path / "notes.bak"
        notes.write_bytes(b"n")
        _write_encrypted_backup(db, self._backup_path(db, "v8"))
        assert other_db_bak.exists()
        assert notes.exists()


class TestAuditStagesRegistered:
    def test_web_export_and_review_change_stages(self) -> None:
        from tube_scout.services.audit_writer import STAGE_FIELDNAMES

        assert "web_export" in STAGE_FIELDNAMES
        assert "review_change" in STAGE_FIELDNAMES
        assert "old_status" in STAGE_FIELDNAMES["review_change"]
        assert "user" in STAGE_FIELDNAMES["web_export"]
