"""T018 RED — `tube-scout doctor` heavy-path probe contract.

Spec 022 Stream A — User Story 2, acceptance 1-2 (FR-001 / SC-002).
Reference: ``specs/022-runtime-stability-vocab-cleanup/contracts/doctor-heavy-path-probe.md``.

Two new `_CheckResult` rows must appear in the doctor output (in addition
to spec 020's ``ASR venv`` / ``Embed venv`` / GPU rows):

    │ ASR venv heavy-path     │ PASS │ tiny model loaded in 1.2s    │
    │ Embed venv heavy-path   │ PASS │ MiniLM model loaded in 0.8s  │

On failure the FAIL row must surface a 1-line root-cause hint
(first line of subprocess stderr) plus an explicit recovery command
(``uv sync --extra {asr,embed} --force-resync``).

Three scenarios:
    (a) ASR + Embed venv both OK → PASS + latency note in detail.
    (b) Embed venv torch C10 fail injection → FAIL + recovery wording.
    (c) doctor total latency budget ≤ 10 sec (sum of two probe budgets).
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Test helper — fake subprocess wrapping a single .run callable.
# Mirrors `_FakeSubprocess` in test_doctor_runtime_consistency.py so the
# doctor module-level `subprocess` attribute can be monkey-patched cleanly.
# ---------------------------------------------------------------------------


class _FakeSubprocess:
    """Minimal stand-in for the `subprocess` module."""

    def __init__(self, fake_run):
        self._fake_run = fake_run

    def run(self, *args, **kwargs):
        return self._fake_run(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


# ---------------------------------------------------------------------------
# Heavy-path probe functions must exist on the doctor module surface.
# ---------------------------------------------------------------------------


def test_check_asr_venv_heavy_function_exists() -> None:
    """`_check_asr_venv_heavy` returns a single _CheckResult labelled
    `ASR venv heavy-path`."""
    from tube_scout.cli.doctor import _check_asr_venv_heavy, _CheckResult

    r = _check_asr_venv_heavy()
    assert isinstance(r, _CheckResult)
    assert r.label == "ASR venv heavy-path", r.label


def test_check_embed_venv_heavy_function_exists() -> None:
    """`_check_embed_venv_heavy` returns a single _CheckResult labelled
    `Embed venv heavy-path`."""
    from tube_scout.cli.doctor import _check_embed_venv_heavy, _CheckResult

    r = _check_embed_venv_heavy()
    assert isinstance(r, _CheckResult)
    assert r.label == "Embed venv heavy-path", r.label


# ---------------------------------------------------------------------------
# Scenario (a) — both venvs OK → PASS + latency note.
# ---------------------------------------------------------------------------


def test_asr_heavy_path_pass_when_model_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ASR venv subprocess prints 'OK' → PASS + latency in detail."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _PASS

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    (asr_venv / "bin").mkdir()
    (asr_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )

    def fake_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "faster_whisper" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_asr_venv_heavy()
    assert r.status == _PASS, r
    # Latency note required — contract states "tiny model loaded in 1.2s".
    assert "s" in r.detail.lower(), r.detail
    # "loaded" wording — contract examples in spec
    assert "loaded" in r.detail.lower() or "load" in r.detail.lower(), r.detail


def test_embed_heavy_path_pass_when_model_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Embed venv subprocess prints 'OK' → PASS + latency in detail."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _PASS

    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    (embed_venv / "bin").mkdir()
    (embed_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "sentence_transformers" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_embed_venv_heavy()
    assert r.status == _PASS, r
    assert "s" in r.detail.lower(), r.detail


# ---------------------------------------------------------------------------
# Scenario (a) — KINETO env var must be injected for the embed probe.
# ---------------------------------------------------------------------------


def test_embed_heavy_path_injects_kineto_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Embed probe subprocess `env=` must carry KINETO_DISABLE_CPU_BACKEND=1."""
    from tube_scout.cli import doctor as doctor_mod

    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    (embed_venv / "bin").mkdir()
    (embed_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    captured: dict[str, dict | None] = {"env": None}

    def fake_run(cmd, **kwargs):
        captured["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    doctor_mod._check_embed_venv_heavy()
    env = captured["env"]
    assert env is not None, "embed heavy-path must pass env=dict to subprocess.run"
    assert env.get("KINETO_DISABLE_CPU_BACKEND") == "1", env


# ---------------------------------------------------------------------------
# Scenario (b) — Embed venv torch C10 fail → FAIL + recovery wording.
# ---------------------------------------------------------------------------


def test_embed_heavy_path_fail_on_c10_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Embed venv subprocess exit != 0 with C10 stderr → FAIL + recovery."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    (embed_venv / "bin").mkdir()
    (embed_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    c10_stderr = (
        "c10::Error: ApproximateClock dual-read assert "
        "(fast_1 >= fast_0)\n"
        "  File \"<string>\", line 1\n"
    )

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=c10_stderr)

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_embed_venv_heavy()
    assert r.status == _FAIL, r
    # Root-cause hint: first stderr line surfaced.
    assert "c10" in r.detail.lower() or "c10" in (r.verbose_detail or "").lower(), r
    # Recovery wording: must direct operator at the authoritative
    # `tube-scout doctor --sync-isolated-venvs` entry point. The earlier
    # `uv sync --extra embed --force-resync` wording was wrong on two
    # counts (`--force-resync` is not a uv flag; the command would leak
    # the embed extra into the main `.venv`, violating Invariant §5)
    # and was replaced after operator onboarding on aidongju surfaced
    # the bug.
    detail_blob = (r.detail + " " + (r.verbose_detail or "")).lower()
    assert "tube-scout doctor --sync-isolated-venvs" in detail_blob, r
    assert "--force-resync" not in detail_blob, r


def test_asr_heavy_path_fail_recovery_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ASR venv subprocess fail → FAIL + `tube-scout doctor --sync-isolated-venvs`."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    (asr_venv / "bin").mkdir()
    (asr_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr="RuntimeError: faster-whisper model download failed\n",
        )

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_asr_venv_heavy()
    assert r.status == _FAIL, r
    detail_blob = (r.detail + " " + (r.verbose_detail or "")).lower()
    # See sibling test for the rationale on dropping the
    # `--force-resync` wording (operator onboarding bug surfaced 2026-05-24).
    assert "tube-scout doctor --sync-isolated-venvs" in detail_blob, r
    assert "--force-resync" not in detail_blob, r


# ---------------------------------------------------------------------------
# Scenario (a) — absent venv directory → FAIL fast (no subprocess call).
# ---------------------------------------------------------------------------


def test_heavy_path_fail_when_venv_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heavy-path probe must short-circuit FAIL when the venv directory
    does not exist — prerequisite per contract behavior table."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "absent_asr"
    embed_venv = tmp_path / "absent_embed"

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    asr_r = doctor_mod._check_asr_venv_heavy()
    embed_r = doctor_mod._check_embed_venv_heavy()
    assert asr_r.status == _FAIL, asr_r
    assert embed_r.status == _FAIL, embed_r


# ---------------------------------------------------------------------------
# Scenario (c) — total latency budget ≤ 10 sec.
# ---------------------------------------------------------------------------


def test_doctor_heavy_path_latency_budget_under_10s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combined ASR + Embed heavy-path probes must complete in ≤ 10 sec
    (mock subprocess returns instantly — verifies probe wiring does not
    add overhead beyond a single subprocess call per probe)."""
    from tube_scout.cli import doctor as doctor_mod

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    (asr_venv / "bin").mkdir()
    (asr_venv / "bin" / "python").touch()
    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    (embed_venv / "bin").mkdir()
    (embed_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    t0 = time.monotonic()
    asr_r = doctor_mod._check_asr_venv_heavy()
    embed_r = doctor_mod._check_embed_venv_heavy()
    elapsed = time.monotonic() - t0
    assert elapsed <= 10.0, f"heavy-path probes took {elapsed:.2f}s"
    # Sanity — both PASS with mocked OK
    assert "PASS" in asr_r.status, asr_r
    assert "PASS" in embed_r.status, embed_r


def test_heavy_path_subprocess_timeout_is_10s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each heavy-path probe must pass timeout=10 to subprocess.run."""
    from tube_scout.cli import doctor as doctor_mod

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    (asr_venv / "bin").mkdir()
    (asr_venv / "bin" / "python").touch()
    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    (embed_venv / "bin").mkdir()
    (embed_venv / "bin" / "python").touch()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    captured: list[float | None] = []

    def fake_run(cmd, **kwargs):
        captured.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    doctor_mod._check_asr_venv_heavy()
    doctor_mod._check_embed_venv_heavy()

    assert captured, "no subprocess.run call captured"
    for t in captured:
        assert t == 10, f"expected timeout=10, got {t!r}"


# ---------------------------------------------------------------------------
# Wired into _run_checks — main probe surface lists 2 new rows after the
# existing isolated venv block, before `Main venv leak`.
# ---------------------------------------------------------------------------


def test_run_checks_includes_heavy_path_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_run_checks` emits the 2 heavy-path rows immediately after the
    spec 020 isolated-venv block and before `Main venv leak`."""
    from tube_scout.cli import doctor as doctor_mod

    labels = [r.label for r in doctor_mod._run_checks(verbose=False)]
    for required in (
        "ASR venv",
        "ASR venv GPU",
        "ASR venv heavy-path",
        "Embed venv",
        "Embed venv GPU",
        "Embed venv heavy-path",
        "Main venv leak",
    ):
        assert required in labels, f"missing row: {required!r} in {labels}"

    idx = {label: labels.index(label) for label in (
        "ASR venv GPU",
        "ASR venv heavy-path",
        "Embed venv GPU",
        "Embed venv heavy-path",
        "Main venv leak",
    )}
    # heavy-path rows render after their corresponding GPU rows
    assert idx["ASR venv heavy-path"] > idx["ASR venv GPU"], idx
    assert idx["Embed venv heavy-path"] > idx["Embed venv GPU"], idx
    # Both heavy-path rows render before Main venv leak
    assert idx["Main venv leak"] > idx["ASR venv heavy-path"], idx
    assert idx["Main venv leak"] > idx["Embed venv heavy-path"], idx
