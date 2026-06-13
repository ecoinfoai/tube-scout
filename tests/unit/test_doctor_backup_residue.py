"""T028 RED — Spec 025 doctor probe: "Backup plaintext residue".

A closure-protocol gate that scans ``data/*/02_analyze/content/*.bak`` for
plaintext migration backups. Per spec 025 FR-016/017, every ``.bak`` produced
by ``storage/migrate.py`` must be Fernet-encrypted at rest; a plaintext
residue is a privacy regression.

The probe must:

- PASS when no ``.bak`` files exist (fresh checkout / pre-migration).
- PASS when every discovered ``.bak`` is encrypted.
- FAIL when ANY ``.bak`` is plaintext, naming the offending path(s).

Encryption detection is delegated to
``tube_scout.storage.backup_crypto.is_encrypted``.
"""

from __future__ import annotations

from pathlib import Path

from cryptography.fernet import Fernet


def _make_encrypted_bak(path: Path) -> None:
    """Write a Fernet-encrypted ``.bak`` file at ``path``."""
    token = Fernet(Fernet.generate_key()).encrypt(b"SQLite format 3\x00fake")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(token)


def _make_plaintext_bak(path: Path) -> None:
    """Write a plaintext (unencrypted) ``.bak`` file at ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"SQLite format 3\x00plaintext-snapshot")


def test_residue_pass_when_no_bak(tmp_path: Path) -> None:
    """No ``.bak`` files anywhere → PASS."""
    from tube_scout.cli.doctor import _PASS, _check_backup_plaintext_residue

    (tmp_path / "nursing" / "02_analyze" / "content").mkdir(parents=True)
    result = _check_backup_plaintext_residue(data_root=tmp_path)
    assert result.label == "Backup plaintext residue", result
    assert result.status == _PASS, result


def test_residue_pass_when_all_encrypted(tmp_path: Path) -> None:
    """Every discovered ``.bak`` encrypted → PASS."""
    from tube_scout.cli.doctor import _PASS, _check_backup_plaintext_residue

    content = tmp_path / "nursing" / "02_analyze" / "content"
    _make_encrypted_bak(content / "content_reuse.db.v8.bak")
    _make_encrypted_bak(content / "content_reuse.db.v5.bak")

    result = _check_backup_plaintext_residue(data_root=tmp_path)
    assert result.status == _PASS, result


def test_residue_fail_when_plaintext_present(tmp_path: Path) -> None:
    """Any plaintext ``.bak`` → FAIL with the path named in the detail."""
    from tube_scout.cli.doctor import _FAIL, _check_backup_plaintext_residue

    content = tmp_path / "nursing" / "02_analyze" / "content"
    _make_encrypted_bak(content / "content_reuse.db.v8.bak")
    plaintext = content / "content_reuse.db.v5.bak"
    _make_plaintext_bak(plaintext)

    result = _check_backup_plaintext_residue(data_root=tmp_path)
    assert result.status == _FAIL, result
    assert "content_reuse.db.v5.bak" in result.detail, result.detail


def test_residue_fail_counts_across_departments(tmp_path: Path) -> None:
    """Plaintext ``.bak`` in any department FAILs and reports a count."""
    from tube_scout.cli.doctor import _FAIL, _check_backup_plaintext_residue

    _make_plaintext_bak(
        tmp_path / "nursing" / "02_analyze" / "content" / "a.db.v8.bak"
    )
    _make_plaintext_bak(
        tmp_path / "dental" / "02_analyze" / "content" / "b.db.v8.bak"
    )

    result = _check_backup_plaintext_residue(data_root=tmp_path)
    assert result.status == _FAIL, result
    assert "2" in result.detail, result.detail


def test_residue_pass_when_data_root_absent(tmp_path: Path) -> None:
    """Missing data root → PASS (nothing to scan)."""
    from tube_scout.cli.doctor import _PASS, _check_backup_plaintext_residue

    result = _check_backup_plaintext_residue(data_root=tmp_path / "nope")
    assert result.status == _PASS, result
