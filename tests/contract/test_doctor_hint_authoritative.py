"""Contract: doctor FAIL hints must direct operator to the authoritative entry point.

Background
----------

Spec 022 era doctor.py introduced ``uv sync --extra {asr,embed} --force-resync`` as
the recovery hint for ASR/Embed venv FAIL surfaces. Two operator problems followed:

1. ``--force-resync`` is *not* a uv CLI flag (it is the Python kwarg on
   ``isolated_venv.ensure_{asr,embed}_venv``). Running the literal hint fails:
   ``error: unexpected argument '--force-resync' found``.

2. Even if rewritten to ``uv sync --extra asr`` (valid uv command), running it
   from the project root installs the heavy ML deps into the *main* ``.venv`` —
   precisely the Invariant §5 violation that ``Main venv leak: PASS`` defends.

The authoritative entry point for re-creating the isolated venvs is the
already-existing CLI flag::

    uv run tube-scout doctor --sync-isolated-venvs

It calls ``isolated_venv.ensure_asr_venv(force_resync=True)`` +
``ensure_embed_venv(force_resync=True)`` which target the dedicated venv
locations under ``~/.cache/tube-scout/venvs/`` — keeping the main venv lean.

A separate failure mode is *heavy-path timeout* (model load > 10s). The root
cause there is an empty HuggingFace cache (first-run weight download), not a
broken venv. Reinstalling the venv changes nothing — the operator needs to
pre-warm the model cache.

Contract
--------

Across every FAIL branch of the four venv-related probes
(``_probe_isolated_venv`` ASR/Embed × ``_check_{asr,embed}_venv_heavy``) the
operator-facing detail string MUST:

- contain ``tube-scout doctor --sync-isolated-venvs`` (authoritative recovery),
- never contain the misleading literal ``--force-resync`` (not a uv flag),
- never instruct the operator to run ``uv sync --extra {asr,embed}`` standalone
  (would leak into main venv).

Heavy-path timeout FAILs additionally MUST contain a pre-warm hint pointing to
the venv-local Python plus the model identifier, so the operator can populate
the HuggingFace cache without a venv rebuild.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


class _FakeSubprocess:
    """Minimal stand-in for the ``subprocess`` module (mirrors sibling tests)."""

    def __init__(self, fake_run):
        self._fake_run = fake_run

    def run(self, *args, **kwargs):
        return self._fake_run(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _detail_blob(check_result) -> str:
    """Concatenate visible + verbose detail for substring assertions.

    Case-preserving so model identifiers like ``all-MiniLM-L6-v2`` round-trip
    exactly.
    """
    return check_result.detail + " " + (check_result.verbose_detail or "")


def _assert_authoritative_recovery(check_result) -> None:
    blob = _detail_blob(check_result)
    assert "tube-scout doctor --sync-isolated-venvs" in blob, (
        "Hint must direct operator to the authoritative recovery entry point; "
        f"got: {check_result.detail!r} / {check_result.verbose_detail!r}"
    )
    assert "--force-resync" not in blob, (
        "Hint must not advertise --force-resync (not a uv CLI flag); "
        f"got: {check_result.detail!r}"
    )
    # Authoritative entry point is `tube-scout doctor --sync-isolated-venvs`;
    # the hint must never instruct a standalone main-venv `uv sync --extra …`,
    # which would leak heavy ML deps into `.venv` (Invariant §5 violation).
    # The pre-warm hint embeds the literal `… --extra asr`/`… --extra embed`
    # inside a Python `-c` command string (subprocess invocation, not a uv
    # invocation), so we strip those one-liner contexts before checking.
    sanitized = blob.replace('SentenceTransformer(\'all-MiniLM-L6-v2\')', '')
    sanitized = sanitized.replace("WhisperModel('tiny')", '')
    assert "uv sync --extra asr" not in sanitized, (
        "Hint must not instruct main-venv install of asr extra; "
        f"got: {check_result.detail!r}"
    )
    assert "uv sync --extra embed" not in sanitized, (
        "Hint must not instruct main-venv install of embed extra; "
        f"got: {check_result.detail!r}"
    )


def _assert_heavy_path_prewarm(check_result, *, model_hint: str) -> None:
    blob = _detail_blob(check_result)
    # Pre-warm hint should reference the venv-local python and the model id.
    assert "bin/python" in blob, (
        "Heavy-path timeout hint must reference venv-local interpreter for cache warming; "
        f"got: {check_result.detail!r}"
    )
    assert model_hint in blob, (
        f"Heavy-path timeout hint must name the model id {model_hint!r}; "
        f"got: {check_result.detail!r}"
    )


# ---------------------------------------------------------------------------
# (1) Lightweight ASR/Embed venv probes — absent + import-fail branches.
# ---------------------------------------------------------------------------


def test_asr_venv_absent_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli.doctor import _FAIL, _probe_isolated_venv_version

    asr_venv = tmp_path / "absent_asr"

    result = _probe_isolated_venv_version(
        venv_path=asr_venv,
        import_target="faster_whisper",
        package_label="faster-whisper",
        extra="asr",
    )
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


def test_embed_venv_absent_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli.doctor import _FAIL, _probe_isolated_venv_version

    embed_venv = tmp_path / "absent_embed"

    result = _probe_isolated_venv_version(
        venv_path=embed_venv,
        import_target="sentence_transformers",
        package_label="sentence-transformers",
        extra="embed",
    )
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


def test_asr_venv_import_fail_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL, _probe_isolated_venv_version

    asr_venv = tmp_path / "asr"
    (asr_venv / "bin").mkdir(parents=True)
    (asr_venv / "bin" / "python").touch()

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="ImportError: No module named faster_whisper\n"
        )

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    result = _probe_isolated_venv_version(
        venv_path=asr_venv,
        import_target="faster_whisper",
        package_label="faster-whisper",
        extra="asr",
    )
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


# ---------------------------------------------------------------------------
# (2) Heavy-path probes — absent branch.
# ---------------------------------------------------------------------------


def test_asr_heavy_absent_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", tmp_path / "absent_asr"
    )
    result = doctor_mod._check_asr_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


def test_embed_heavy_absent_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", tmp_path / "absent_embed"
    )
    result = doctor_mod._check_embed_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


# ---------------------------------------------------------------------------
# (3) Heavy-path probes — timeout branch (model load > 10s).
#     Distinct failure mode: empty HuggingFace cache, not broken venv.
#     Pre-warm hint required in addition to the authoritative recovery line.
# ---------------------------------------------------------------------------


def test_asr_heavy_timeout_hint_includes_prewarm_one_liner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "asr"
    (asr_venv / "bin").mkdir(parents=True)
    (asr_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    result = doctor_mod._check_asr_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)
    _assert_heavy_path_prewarm(result, model_hint="tiny")


def test_embed_heavy_timeout_hint_includes_prewarm_one_liner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    embed_venv = tmp_path / "embed"
    (embed_venv / "bin").mkdir(parents=True)
    (embed_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    result = doctor_mod._check_embed_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)
    _assert_heavy_path_prewarm(result, model_hint="all-MiniLM-L6-v2")


# ---------------------------------------------------------------------------
# (4) Heavy-path probes — OSError + nonzero subprocess exit branches.
# ---------------------------------------------------------------------------


def test_asr_heavy_oserror_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "asr"
    (asr_venv / "bin").mkdir(parents=True)
    (asr_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )

    def fake_run(cmd, **kwargs):
        raise OSError("Permission denied")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    result = doctor_mod._check_asr_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)


def test_embed_heavy_nonzero_exit_hint_points_to_doctor_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    embed_venv = tmp_path / "embed"
    (embed_venv / "bin").mkdir(parents=True)
    (embed_venv / "bin" / "python").touch()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="RuntimeError: SentenceTransformer load failed\n"
        )

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    result = doctor_mod._check_embed_venv_heavy()
    assert result.status == _FAIL
    _assert_authoritative_recovery(result)
