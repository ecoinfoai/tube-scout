"""Unit tests for encrypted migration backups (spec 025 T008, FR-016).

The 5 migration runners (``migrate_to_v5..v9``) each take an out-of-band
``.vN.bak`` snapshot before destructive DDL. Spec 025 FR-016 mandates that
such a snapshot is NEVER left on disk as plaintext: the Fernet key must be
resolved first so a missing key fails fast before any plaintext copy is
produced.

These tests drive the v9 runner (smallest pre-state to seed) and assert:

* A successful migration leaves an encrypted ``.v8.bak`` that decrypts back
  to the exact pre-migration bytes.
* A migration with no backup key raises ``BackupKeyError`` and leaves NO
  ``.vN.bak`` plaintext file behind; the source DB is unchanged.

The v8 runner (whose ``.v7.bak`` lacks a dedicated backup-shape test in
``test_v8_migration.py``) gets a parallel encrypted-backup assertion here.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from tests.unit.test_v8_migration import _seed_broken_v7
from tests.unit.test_v9_migration import _seed_v8_database
from tube_scout.storage.backup_crypto import BackupKeyError, is_encrypted
from tube_scout.storage.migrate import migrate_to_v8, migrate_to_v9

_ENV_KEY = "TUBE_SCOUT_BACKUP_KEY_B64"


def test_migration_produces_encrypted_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """migrate_to_v9 writes an encrypted .v8.bak decrypting to pre-migration bytes."""
    key = Fernet.generate_key()
    monkeypatch.setenv(_ENV_KEY, key.decode())

    db_path = tmp_path / "content_reuse.db"
    _seed_v8_database(db_path)
    pre_bytes = db_path.read_bytes()

    migrate_to_v9(db_path)

    bak = db_path.with_suffix(db_path.suffix + ".v8.bak")
    assert bak.exists(), "expected .v8.bak backup to be produced"
    assert is_encrypted(bak) is True, "backup must be Fernet-encrypted"

    decrypted = Fernet(key).decrypt(bak.read_bytes())
    assert decrypted == pre_bytes, "decrypted backup must equal pre-migration DB"


def test_migration_fails_fast_without_key_leaves_no_plaintext_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing key raises BackupKeyError and leaves no plaintext backup (FR-016)."""
    monkeypatch.delenv(_ENV_KEY, raising=False)

    db_path = tmp_path / "content_reuse.db"
    _seed_v8_database(db_path)
    pre_bytes = db_path.read_bytes()

    with pytest.raises(BackupKeyError):
        migrate_to_v9(db_path)

    bak = db_path.with_suffix(db_path.suffix + ".v8.bak")
    assert not bak.exists(), "no plaintext (or any) backup may be left behind"
    assert db_path.read_bytes() == pre_bytes, "source DB must be unchanged"


def test_v8_migration_produces_encrypted_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """migrate_to_v8 writes an encrypted .v7.bak decrypting to pre-migration bytes."""
    key = Fernet.generate_key()
    monkeypatch.setenv(_ENV_KEY, key.decode())

    db_path = tmp_path / "content_reuse.db"
    _seed_broken_v7(db_path)
    pre_bytes = db_path.read_bytes()

    migrate_to_v8(db_path)

    bak = db_path.with_suffix(db_path.suffix + ".v7.bak")
    assert bak.exists(), "expected .v7.bak backup to be produced"
    assert is_encrypted(bak) is True, "backup must be Fernet-encrypted"

    decrypted = Fernet(key).decrypt(bak.read_bytes())
    assert decrypted == pre_bytes, "decrypted backup must equal pre-migration DB"
