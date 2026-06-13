"""Fernet-based encryption for SQLite migration backup files (spec 025 FR-016/017).

All `.v*.bak` files produced by ``storage/migrate.py`` are encrypted in-place
so plaintext database snapshots never rest on disk without encryption.

The symmetric key is read exclusively from the ``TUBE_SCOUT_BACKUP_KEY_B64``
environment variable (agenix-managed). The plaintext key is never written to
disk — it lives only in process memory for the duration of the call.

Accepted key format: the raw output of ``Fernet.generate_key()`` — 44-char
url-safe base64 encoding of 32 random bytes. Operators set the env var to the
literal string returned by that call (or equivalently, the agenix secret
contents). Validation is delegated to ``Fernet(key_bytes)`` which raises
``ValueError`` on any key that is not a well-formed 32-byte url-safe base64
value, mapping cleanly to :class:`BackupKeyError`.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

_ENV_KEY = "TUBE_SCOUT_BACKUP_KEY_B64"

# Fernet token version byte 0x80 base64-encodes to b'gAAAAA'. All tokens
# produced by the cryptography library start with this prefix.
_FERNET_MAGIC = b"gAAAAA"


class BackupKeyError(Exception):
    """Raised when the Fernet backup key is absent or invalid.

    All messages are in English so operators can act on them without
    translation. The key is never included in the message.
    """


def resolve_backup_key() -> bytes:
    """Return the Fernet key bytes from TUBE_SCOUT_BACKUP_KEY_B64.

    Resolution:
        Reads the env var, validates it as a Fernet-compatible key (url-safe
        base64, 32 bytes decoded), and returns the raw env-var bytes for use
        as the Fernet key argument. Validation is performed by constructing a
        ``Fernet`` instance — any ``ValueError`` from the library is mapped to
        ``BackupKeyError`` so callers get a uniform error type.

    Returns:
        The Fernet key bytes (44-char url-safe base64 string as bytes).

    Raises:
        BackupKeyError: ``TUBE_SCOUT_BACKUP_KEY_B64`` is not set, is not valid
            url-safe base64, or does not decode to exactly 32 bytes.
    """
    raw = os.environ.get(_ENV_KEY)
    if not raw:
        raise BackupKeyError(
            f"{_ENV_KEY} is not set. "
            "Set it to the output of `python -c "
            "\"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"`"
            " (via agenix for production deployments)."
        )

    key_bytes = raw.encode() if isinstance(raw, str) else raw
    try:
        Fernet(key_bytes)  # validates format: must be url-safe b64 of 32 bytes
    except (ValueError, Exception) as exc:
        raise BackupKeyError(
            f"{_ENV_KEY} is not a valid Fernet key: {exc}. "
            "The value must be the exact output of Fernet.generate_key() — "
            "a 44-character url-safe base64 string encoding 32 random bytes."
        ) from exc

    return key_bytes


def is_encrypted(path: Path) -> bool:
    """Return True if path contains a Fernet-encrypted token.

    Detection is based on the Fernet token magic prefix ``b'gAAAAA'``
    (version byte 0x80 base64-encoded). Any file that does not start with
    this prefix — including plaintext SQLite databases, arbitrary binary
    data, and empty files — returns False.

    Args:
        path: Filesystem path to the backup file to inspect.

    Returns:
        True if the file content starts with the Fernet magic prefix,
        False otherwise (including empty files).
    """
    try:
        header = path.read_bytes()[: len(_FERNET_MAGIC)]
    except OSError:
        return False
    return header == _FERNET_MAGIC


def encrypt_backup_file(path: Path) -> None:
    """Encrypt a plaintext .bak file in-place using Fernet (spec 025 FR-016).

    The operation is idempotent: if the file already contains a Fernet token
    (detected via the ``b'gAAAAA'`` magic prefix), this function returns
    immediately without modifying the file.

    The write is atomic: ciphertext is first written to a sibling temp file
    in the same directory, then ``os.replace`` is used to swap it into place.
    If any step before the atomic replace fails (including key resolution),
    the original plaintext file remains byte-identical. A missing key raises
    ``BackupKeyError`` before the file is opened for reading, ensuring no
    partial or corrupt state can be written.

    Args:
        path: Filesystem path to the plaintext backup file to encrypt.

    Raises:
        BackupKeyError: ``TUBE_SCOUT_BACKUP_KEY_B64`` is not set or invalid.
            The original file is guaranteed unmodified.
        OSError: A filesystem error occurred during read or atomic write.
    """
    # Resolve key first — fail before touching any file content (FR-016).
    key = resolve_backup_key()

    # Idempotent guard: already encrypted → no-op.
    if is_encrypted(path):
        return

    plaintext = path.read_bytes()
    ciphertext = Fernet(key).encrypt(plaintext)

    # Atomic write: write to a temp sibling, then os.replace into place.
    # os.replace is atomic on POSIX (same filesystem) so a crash between
    # write and replace leaves the original intact.
    tmp_path: Path | None = None
    try:
        fd, tmp_str = tempfile.mkstemp(
            prefix=path.name + ".tmp.",
            dir=path.parent,
        )
        tmp_path = Path(tmp_str)
        try:
            os.set_inheritable(fd, False)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as f:
            f.write(ciphertext)
        os.replace(tmp_path, path)
        tmp_path = None  # replace succeeded; no cleanup needed
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def encrypt_existing_plaintext_backups(db_path: Path) -> int:
    """Encrypt all plaintext sibling .v*.bak files of db_path in one pass.

    Scans the directory of ``db_path`` for files matching the migration
    backup naming convention — ``<db_path.name>.v*.bak`` (e.g.
    ``content_reuse.db.v5.bak``, ``content_reuse.db.v8.bak``) — and
    encrypts any that are not already encrypted. Already-encrypted siblings
    are skipped (is_encrypted check). The call is idempotent: a second
    invocation with all siblings already encrypted returns 0.

    This function is intended for the one-time conversion of backups that
    were written before encryption was enabled (spec 025 D-3).

    Args:
        db_path: Filesystem path to the live SQLite database. Backup siblings
            are discovered in ``db_path.parent`` matching
            ``<db_path.name>.v*.bak``.

    Returns:
        The number of plaintext files converted (0 if all were already
        encrypted or no backup files exist).

    Raises:
        BackupKeyError: The backup key env var is not set or invalid.
    """
    pattern = db_path.name + ".v*.bak"
    siblings = sorted(db_path.parent.glob(pattern))

    converted = 0
    for bak in siblings:
        if not is_encrypted(bak):
            encrypt_backup_file(bak)
            converted += 1

    return converted
