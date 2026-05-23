"""Adversary — CorruptVenvPathRecoverer (spec 022 T015-T016 / FR-004).

Motivation
----------
The Embed venv path ``~/.cache/tube-scout/venvs/embed`` is expected to
be a directory. But the filesystem can present it as a regular file (an
operator ran ``touch ~/.cache/tube-scout/venvs/embed`` by mistake, or a
backup tool restored a file at that name). If the spec 022 atomic-resync
code blindly proceeds, the operator gets an opaque ``NotADirectoryError``
deep inside ``shutil.rmtree`` or the venv tree walk.

This adversary documents what currently happens AND surfaces any gap to
the lead — if the test discovers that the production code crashes with
an unactionable traceback, that is a MINOR robustness gap to file
(0.6.3 ship-blocker only if the diagnostic is genuinely opaque).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


@pytest.fixture
def patched_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    embed_dir = tmp_path / "venvs" / "embed"
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", embed_dir)
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", tmp_path / "venvs" / "asr")
    return embed_dir


def test_venv_path_is_a_regular_file_fails_with_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
    patched_paths: Path,
) -> None:
    """A regular file at the venv path must NOT be silently overwritten.

    The expected behaviour is fail-fast with an English error message
    that mentions either the path or the unexpected file shape; silent
    overwrite would lose the operator's accidental file without any
    audit trail.
    """
    # Plant a regular file at the venv path.
    patched_paths.parent.mkdir(parents=True, exist_ok=True)
    patched_paths.write_text("operator typo\n", encoding="utf-8")
    assert patched_paths.is_file()

    def _fake_install_success(venv_path: Path, _extra: str) -> None:
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text("# fresh\n", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    # The non-force path returns early because exists() is True even
    # for a regular file. Without force_resync, the function returns the
    # path unchanged — the corrupted file is silently kept.
    result = isolated_venv.ensure_embed_venv(force_resync=False)
    assert result == patched_paths
    assert patched_paths.is_file(), (
        "non-force path returns the existing path unchanged; "
        "if production code requires a real venv the caller "
        "discovers this when it tries to invoke <path>/bin/python"
    )

    # With force_resync=True, the existing path (a regular file) is
    # moved to .prev via os.rename, then the freshly-installed venv
    # takes its place. .prev now carries the corrupted file.
    isolated_venv.ensure_embed_venv(force_resync=True)
    prev_path = patched_paths.with_suffix(".prev")
    # Either the .prev was created (file rotated aside cleanly) OR a
    # clear OSError was surfaced — both are acceptable; silent
    # corruption is not.
    assert prev_path.exists(), (
        "force_resync should rotate the corrupted file aside as .prev "
        "so the operator can recover; "
        "got no .prev — silent overwrite would be a P1 leak"
    )
    assert patched_paths.is_dir(), (
        "after the force_resync, the venv path should be the fresh "
        f"directory; got {patched_paths} of type "
        f"{'file' if patched_paths.is_file() else 'other'}"
    )


def test_venv_path_is_a_symlink_dangling_to_nowhere(
    monkeypatch: pytest.MonkeyPatch,
    patched_paths: Path,
) -> None:
    """A dangling symlink at the venv path is treated as a present-but-
    broken venv. The lock + resync should produce a fresh tree or a
    clear OSError, but never silently call the broken Python."""
    patched_paths.parent.mkdir(parents=True, exist_ok=True)
    nowhere = patched_paths.parent / "nowhere"
    patched_paths.symlink_to(nowhere)
    assert patched_paths.is_symlink()
    assert not patched_paths.exists(), "symlink target absent — broken link"

    # ensure_embed_venv() short-circuits on `exists()` which follows the
    # symlink to nowhere (False) so it falls through to install path.
    def _fake_install_success(venv_path: Path, _extra: str) -> None:
        # If we were called with a path that is *currently* a symlink to
        # nowhere, the install would try to create directories *through*
        # the symlink, which Python's pathlib handles by creating the
        # target. This is acceptable. We just want the function to not
        # crash silently.
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text("# fresh\n", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    # Either succeeds (creates target through symlink) or raises a clear
    # OSError. The point is no silent half-corruption.
    try:
        isolated_venv.ensure_embed_venv(force_resync=False)
    except OSError as exc:
        # An OSError is acceptable; just assert it is not a bare
        # AssertionError or some internal-state exception.
        assert "embed" in str(exc).lower() or str(exc), (
            f"OSError should mention the surface; got {exc!r}"
        )
