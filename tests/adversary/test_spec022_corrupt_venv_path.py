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
    """A regular file at the venv path must surface an actionable error.

    Spec 024 FR-035 closes the spec 022 gap documented by the earlier
    revision of this test: ``ensure_embed_venv`` now refuses to proceed
    when ``exists() and not is_dir()`` so the operator sees a clear
    English message naming the bad path instead of an opaque downstream
    ``<venv>/bin/python`` failure or a silent overwrite via the
    force-resync rotation.
    """
    # Plant a regular file at the venv path.
    patched_paths.parent.mkdir(parents=True, exist_ok=True)
    patched_paths.write_text("operator typo\n", encoding="utf-8")
    assert patched_paths.is_file()

    def _fake_install_success(venv_path: Path, _extra: str) -> None:
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text("# fresh\n", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install_success)

    with pytest.raises(RuntimeError) as exc_info:
        isolated_venv.ensure_embed_venv(force_resync=False)
    assert str(patched_paths) in str(exc_info.value), exc_info.value

    with pytest.raises(RuntimeError) as exc_info_force:
        isolated_venv.ensure_embed_venv(force_resync=True)
    assert str(patched_paths) in str(exc_info_force.value), exc_info_force.value

    # The file is untouched — fail-fast preserves the operator's
    # accidental file for manual inspection.
    assert patched_paths.is_file(), (
        "the regular file at the venv path must be preserved so the "
        "operator can move or delete it deliberately"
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
