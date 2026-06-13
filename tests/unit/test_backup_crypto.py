"""Unit tests for storage/backup_crypto.py (spec 025 T006).

TDD RED phase — all tests expected to FAIL until T007 implementation lands.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet


# ---------------------------------------------------------------------------
# Import the module under test (expected to be absent in RED phase)
# ---------------------------------------------------------------------------
from tube_scout.storage.backup_crypto import (
    BackupKeyError,
    encrypt_backup_file,
    encrypt_existing_plaintext_backups,
    is_encrypted,
    resolve_backup_key,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SQLITE_HEADER = b"SQLite format 3\x00" + b"\x00" * 84  # 100-byte SQLite header stub


def _make_key() -> bytes:
    """Return a fresh valid Fernet key (44-char url-safe base64, 32B decoded)."""
    return Fernet.generate_key()


def _make_plaintext_db(tmp_path: Path, name: str = "content_reuse.db") -> Path:
    """Write a fake SQLite-header file and return its path."""
    p = tmp_path / name
    p.write_bytes(_SQLITE_HEADER)
    return p


def _make_plaintext_bak(tmp_path: Path, suffix: str = ".v5.bak") -> Path:
    """Write a fake plaintext backup adjacent to a db file."""
    db = tmp_path / "content_reuse.db"
    db.write_bytes(_SQLITE_HEADER)
    bak = tmp_path / (db.name + suffix)
    bak.write_bytes(_SQLITE_HEADER)
    return bak


# ---------------------------------------------------------------------------
# is_encrypted
# ---------------------------------------------------------------------------


class TestIsEncrypted:
    def test_fernet_token_is_encrypted(self, tmp_path: Path) -> None:
        key = _make_key()
        ct = Fernet(key).encrypt(b"some database bytes")
        p = tmp_path / "test.v5.bak"
        p.write_bytes(ct)

        assert is_encrypted(p) is True

    def test_sqlite_header_is_not_encrypted(self, tmp_path: Path) -> None:
        p = tmp_path / "test.v5.bak"
        p.write_bytes(_SQLITE_HEADER)

        assert is_encrypted(p) is False

    def test_arbitrary_plaintext_is_not_encrypted(self, tmp_path: Path) -> None:
        p = tmp_path / "plain.bak"
        p.write_bytes(b"just some random bytes that are not a fernet token")

        assert is_encrypted(p) is False

    def test_empty_file_is_not_encrypted(self, tmp_path: Path) -> None:
        p = tmp_path / "empty.bak"
        p.write_bytes(b"")

        assert is_encrypted(p) is False


# ---------------------------------------------------------------------------
# resolve_backup_key
# ---------------------------------------------------------------------------


class TestResolveBackupKey:
    def test_returns_key_bytes_when_env_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        key = _make_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        result = resolve_backup_key()

        assert result == key

    def test_raises_when_env_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("TUBE_SCOUT_BACKUP_KEY_B64", raising=False)

        with pytest.raises(BackupKeyError):
            resolve_backup_key()

    def test_raises_on_invalid_base64(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", "!!!not-valid-base64!!!")

        with pytest.raises(BackupKeyError):
            resolve_backup_key()

    def test_raises_on_wrong_length(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 10 bytes encoded — valid base64, wrong length (not 32B)
        import base64
        short = base64.urlsafe_b64encode(b"short_key")
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", short.decode())

        with pytest.raises(BackupKeyError):
            resolve_backup_key()

    def test_error_message_is_english(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("TUBE_SCOUT_BACKUP_KEY_B64", raising=False)

        with pytest.raises(BackupKeyError) as exc_info:
            resolve_backup_key()

        # Message must be non-empty ASCII (English)
        msg = str(exc_info.value)
        assert msg
        assert "TUBE_SCOUT_BACKUP_KEY_B64" in msg


# ---------------------------------------------------------------------------
# encrypt_backup_file — round-trip
# ---------------------------------------------------------------------------


class TestEncryptBackupFile:
    def test_round_trip(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Encrypt in-place then decrypt → bytes equal original."""
        key = _make_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        original = b"SQLite format 3\x00" + os.urandom(84)
        p = tmp_path / "content_reuse.db.v5.bak"
        p.write_bytes(original)

        encrypt_backup_file(p)

        assert is_encrypted(p)
        decrypted = Fernet(key).decrypt(p.read_bytes())
        assert decrypted == original

    def test_idempotent_already_encrypted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Calling encrypt_backup_file on an already-encrypted file is a no-op."""
        key = _make_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        original = b"fake db bytes"
        p = tmp_path / "content_reuse.db.v5.bak"
        p.write_bytes(original)

        # First call encrypts
        encrypt_backup_file(p)
        content_after_first = p.read_bytes()

        # Second call must be a no-op (content unchanged, still decryptable)
        encrypt_backup_file(p)
        content_after_second = p.read_bytes()

        assert content_after_first == content_after_second
        assert is_encrypted(p)
        assert Fernet(key).decrypt(p.read_bytes()) == original

    def test_raises_on_missing_key_and_file_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Key absent → BackupKeyError; plaintext file must remain byte-identical."""
        monkeypatch.delenv("TUBE_SCOUT_BACKUP_KEY_B64", raising=False)

        original = b"SQLite format 3\x00" + b"\x00" * 84
        p = tmp_path / "content_reuse.db.v5.bak"
        p.write_bytes(original)

        with pytest.raises(BackupKeyError):
            encrypt_backup_file(p)

        # File must be completely unchanged
        assert p.read_bytes() == original
        assert not is_encrypted(p)

    def test_atomic_write_temp_file_absent_after_success(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No leftover tmp file in the same directory after a successful encrypt."""
        key = _make_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        p = tmp_path / "content_reuse.db.v5.bak"
        p.write_bytes(b"test db content")

        encrypt_backup_file(p)

        # Only the .bak file itself should exist
        files = list(tmp_path.iterdir())
        assert len(files) == 1
        assert files[0] == p

    def test_temp_file_cleaned_up_on_write_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A write failure mid-encrypt leaves no temp file and original intact."""
        key = _make_key()
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        original = b"SQLite format 3\x00" + os.urandom(84)
        p = tmp_path / "content_reuse.db.v5.bak"
        p.write_bytes(original)

        # Force the write to the temp sibling to fail mid-way by making the
        # file object's write raise OSError. The real fd is still opened and
        # must be closed; os.fdopen returns our wrapper instead.
        real_fdopen = os.fdopen

        class _FailingWriter:
            def __init__(self, fileobj: object) -> None:
                self._fileobj = fileobj

            def write(self, _data: bytes) -> int:
                raise OSError("simulated write failure")

            def __enter__(self) -> "_FailingWriter":
                return self

            def __exit__(self, *exc: object) -> None:
                self._fileobj.close()

        def fake_fdopen(fd: int, mode: str = "r", *args: object, **kwargs: object) -> object:
            return _FailingWriter(real_fdopen(fd, mode, *args, **kwargs))

        monkeypatch.setattr(os, "fdopen", fake_fdopen)

        with pytest.raises(OSError, match="simulated write failure"):
            encrypt_backup_file(p)

        # Original plaintext must be untouched, no temp leftover.
        assert p.read_bytes() == original
        assert not is_encrypted(p)
        files = list(tmp_path.iterdir())
        assert files == [p]


# ---------------------------------------------------------------------------
# encrypt_existing_plaintext_backups
# ---------------------------------------------------------------------------


class TestEncryptExistingPlaintextBackups:
    def _setup_siblings(
        self, tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[Path, bytes, bytes]:
        """Create db_path with sibling .v5.bak, .v6.bak (plaintext) and .v7.bak (encrypted).

        Returns (db_path, original_v5_bytes, original_v6_bytes).
        """
        monkeypatch.setenv("TUBE_SCOUT_BACKUP_KEY_B64", key.decode())

        db_path = tmp_path / "content_reuse.db"
        db_path.write_bytes(_SQLITE_HEADER)

        v5_bytes = b"fake v5 db bytes " + os.urandom(8)
        v6_bytes = b"fake v6 db bytes " + os.urandom(8)

        bak_v5 = tmp_path / "content_reuse.db.v5.bak"
        bak_v5.write_bytes(v5_bytes)

        bak_v6 = tmp_path / "content_reuse.db.v6.bak"
        bak_v6.write_bytes(v6_bytes)

        # Pre-encrypt the v7 backup to simulate an already-encrypted sibling
        v7_original = b"fake v7 db bytes " + os.urandom(8)
        bak_v7 = tmp_path / "content_reuse.db.v7.bak"
        bak_v7.write_bytes(Fernet(key).encrypt(v7_original))

        return db_path, v5_bytes, v6_bytes

    def test_converts_plaintext_siblings_returns_count(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = _make_key()
        db_path, v5_bytes, v6_bytes = self._setup_siblings(tmp_path, key, monkeypatch)

        count = encrypt_existing_plaintext_backups(db_path)

        assert count == 2

    def test_converted_files_are_now_encrypted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = _make_key()
        db_path, v5_bytes, v6_bytes = self._setup_siblings(tmp_path, key, monkeypatch)

        encrypt_existing_plaintext_backups(db_path)

        bak_v5 = tmp_path / "content_reuse.db.v5.bak"
        bak_v6 = tmp_path / "content_reuse.db.v6.bak"
        assert is_encrypted(bak_v5)
        assert is_encrypted(bak_v6)

    def test_converted_files_decrypt_to_original(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = _make_key()
        db_path, v5_bytes, v6_bytes = self._setup_siblings(tmp_path, key, monkeypatch)

        encrypt_existing_plaintext_backups(db_path)

        bak_v5 = tmp_path / "content_reuse.db.v5.bak"
        bak_v6 = tmp_path / "content_reuse.db.v6.bak"
        assert Fernet(key).decrypt(bak_v5.read_bytes()) == v5_bytes
        assert Fernet(key).decrypt(bak_v6.read_bytes()) == v6_bytes

    def test_already_encrypted_sibling_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The already-encrypted .v7.bak must not be touched (content unchanged)."""
        key = _make_key()
        db_path, _, _ = self._setup_siblings(tmp_path, key, monkeypatch)

        bak_v7 = tmp_path / "content_reuse.db.v7.bak"
        v7_content_before = bak_v7.read_bytes()

        encrypt_existing_plaintext_backups(db_path)

        assert bak_v7.read_bytes() == v7_content_before

    def test_idempotent_second_call_returns_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = _make_key()
        db_path, _, _ = self._setup_siblings(tmp_path, key, monkeypatch)

        first = encrypt_existing_plaintext_backups(db_path)
        second = encrypt_existing_plaintext_backups(db_path)

        assert first == 2
        assert second == 0

    def test_no_siblings_returns_zero(self, tmp_path: Path) -> None:
        # No key is set: the zero-sibling path never resolves a key.
        db_path = tmp_path / "content_reuse.db"
        db_path.write_bytes(_SQLITE_HEADER)

        count = encrypt_existing_plaintext_backups(db_path)

        assert count == 0
