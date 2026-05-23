"""Adversary — OperatorRetriesUnderRace (spec 022 T015-T016 / FR-004).

Motivation
----------
Operator hits Ctrl-C halfway through a force_resync (between
``_run_uv_sync`` populating ``<path>.new`` and the rename swap). They
immediately re-run ``tube-scout content embed`` (which calls
``ensure_embed_venv()`` without ``force_resync``). The existing
``<path>`` is still the OLD venv — exists() returns True → the function
short-circuits without rebuilding. The ``.new`` debris from the
interrupted run is still on disk.

Subsequent ``force_resync`` should:
  1. Detect the stale ``.new`` and wipe it before re-populating.
  2. Lock-and-swap succeed without an "already exists" error.

This adversary asserts both invariants. The implementation's
``_atomic_resync`` calls ``shutil.rmtree(new_path)`` if ``new_path``
exists at entry — verifies the "Clear any leftover from a prior failed
attempt" comment is actually enforced.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tube_scout.services import isolated_venv


@pytest.fixture
def patched_embed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    embed_dir = tmp_path / "venvs" / "embed"
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", embed_dir)
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", tmp_path / "venvs" / "asr")
    return embed_dir


def _good_install(venv_path: Path, _extra: str) -> None:
    venv_path.mkdir(parents=True, exist_ok=True)
    (venv_path / "pyvenv.cfg").write_text("# fresh\n", encoding="utf-8")


def test_non_force_short_circuits_when_venv_exists_even_with_stale_new(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed: Path,
) -> None:
    """Non-force path must NOT touch a stale ``.new`` — operator must
    explicitly force_resync to clean up debris."""
    patched_embed.mkdir(parents=True)
    (patched_embed / "pyvenv.cfg").write_text("# v0\n", encoding="utf-8")
    stale_new = patched_embed.with_suffix(patched_embed.suffix + ".new")
    stale_new.mkdir(parents=True)
    (stale_new / "STALE").touch()

    # Sentinel — if _run_uv_sync gets called we know the short-circuit
    # broke.
    called = {"yes": False}

    def _shouldnt_run(*_args, **_kwargs):  # noqa: ANN002, ANN003
        called["yes"] = True
        raise AssertionError("non-force path must not invoke uv sync")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _shouldnt_run)

    result = isolated_venv.ensure_embed_venv(force_resync=False)
    assert result == patched_embed
    assert not called["yes"]
    # Stale .new is still there — but production code never reads it
    # outside _atomic_resync, so this is acceptable until the next
    # force_resync.
    assert stale_new.exists()


def test_force_resync_after_interrupted_run_clears_stale_new(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed: Path,
) -> None:
    """force_resync must wipe a stale ``.new`` from an interrupted prior
    run and then proceed cleanly."""
    patched_embed.mkdir(parents=True)
    (patched_embed / "pyvenv.cfg").write_text("# v0\n", encoding="utf-8")
    stale_new = patched_embed.with_suffix(patched_embed.suffix + ".new")
    stale_new.mkdir(parents=True)
    (stale_new / "INTERRUPTED").write_text("from prior Ctrl-C", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _good_install)

    isolated_venv.ensure_embed_venv(force_resync=True)

    # After the resync, the new authoritative venv must be the freshly-
    # built one (no "INTERRUPTED" sentinel from the prior debris).
    assert (patched_embed / "pyvenv.cfg").read_text(encoding="utf-8") == "# fresh\n"
    assert not (patched_embed / "INTERRUPTED").exists(), (
        "stale .new debris must not be promoted into the new venv"
    )
    # Old v0 was rotated to .prev — operator can roll back.
    prev = patched_embed.with_suffix(".prev")
    assert prev.exists()
    assert (prev / "pyvenv.cfg").read_text(encoding="utf-8") == "# v0\n"


def test_two_sequential_force_resync_calls_are_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    patched_embed: Path,
) -> None:
    """Two back-to-back ``force_resync=True`` calls must both succeed.

    The second call should rotate the result of the first into ``.prev``
    (clobbering the original v0) and produce another fresh venv. The
    on-disk surface remains exactly two trees: ``<path>`` + ``.prev``.
    """
    patched_embed.mkdir(parents=True)
    (patched_embed / "pyvenv.cfg").write_text("# v0\n", encoding="utf-8")

    generation = {"n": 0}

    def _gen_install(venv_path: Path, _extra: str) -> None:
        generation["n"] += 1
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text(
            f"# v{generation['n']}\n", encoding="utf-8"
        )

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _gen_install)

    isolated_venv.ensure_embed_venv(force_resync=True)
    isolated_venv.ensure_embed_venv(force_resync=True)

    # Current is generation 2; .prev is generation 1 (v0 has been
    # clobbered).
    assert (patched_embed / "pyvenv.cfg").read_text(encoding="utf-8") == "# v2\n"
    prev = patched_embed.with_suffix(".prev")
    assert prev.exists()
    assert (prev / "pyvenv.cfg").read_text(encoding="utf-8") == "# v1\n", (
        "double force_resync must produce a v1-in-.prev (one-generation backup)"
    )
    # The v0 should now be GONE — only one .prev generation is kept.
    # We can't directly assert "v0 is nowhere" (it never gets a stable
    # path), but checking that .prev content is v1 is the strongest
    # observable invariant.
