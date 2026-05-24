"""T052 RED — `tube-scout doctor` runtime-consistency contract.

Verifies that ``cli/doctor.py`` reports the spec 020 User Story 5 lines
in the exact format required by
``contracts/asr_embed_isolation.contract.md`` lines 51–58:

    ASR venv: OK (~/.cache/tube-scout/venvs/asr, faster-whisper X / CUDA ..)
    Embed venv: OK (~/.cache/tube-scout/venvs/embed, sentence-transformers X / torch ..)
    Main venv leak: NONE (torch absent in .venv) ✓

The three checks are independent _CheckResult rows so the existing
table renderer continues to work. The test inspects the resulting
``label`` + ``detail`` of each check rather than the rendered table,
to stay decoupled from the rich rendering layer.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Check functions exist
# ---------------------------------------------------------------------------


def test_check_isolated_venvs_function_exists() -> None:
    """`_check_isolated_venvs` returns a list of _CheckResult rows.

    Spec 020 follow-up adds two functional GPU rows interleaved with
    the venv-existence rows, so the list now holds 4 entries:
    ``ASR venv`` / ``ASR venv GPU`` / ``Embed venv`` / ``Embed venv GPU``.
    """
    from tube_scout.cli.doctor import _check_isolated_venvs

    results = _check_isolated_venvs()
    assert isinstance(results, list)
    labels = [r.label for r in results]
    assert labels == [
        "ASR venv", "ASR venv GPU", "Embed venv", "Embed venv GPU"
    ], labels


def test_check_main_venv_leak_function_exists() -> None:
    """`_check_main_venv_leak` returns a single _CheckResult."""
    from tube_scout.cli.doctor import _check_main_venv_leak, _CheckResult

    r = _check_main_venv_leak()
    assert isinstance(r, _CheckResult)


# ---------------------------------------------------------------------------
# ASR venv probe
# ---------------------------------------------------------------------------


def test_check_isolated_venvs_asr_ok_when_venv_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the ASR venv subprocess prints a version → PASS."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _PASS

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        # First field of stdout is the version string.
        if "faster_whisper" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="1.0.3\n", stderr="")
        if "sentence_transformers" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="2.7.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    results = doctor_mod._check_isolated_venvs()
    rows = {r.label: r for r in results}
    asr_row = rows["ASR venv"]
    embed_row = rows["Embed venv"]
    assert asr_row.status == _PASS, asr_row
    # Detail line must follow the contract format
    assert "faster-whisper" in asr_row.detail
    assert "1.0.3" in asr_row.detail
    assert str(asr_venv) in asr_row.detail

    assert embed_row.status == _PASS, embed_row
    assert "sentence-transformers" in embed_row.detail
    assert "2.7.0" in embed_row.detail


def test_check_isolated_venvs_fail_when_venv_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing venv directory → FAIL with `tube-scout doctor --sync-isolated-venvs`.

    The earlier remediation wording (`uv sync --extra {asr,embed}`) was a
    documented operator onboarding bug — running it standalone leaks the heavy
    ML extras into the main `.venv` (Invariant §5 violation). The authoritative
    entry point is the doctor CLI flag.
    """
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    asr_venv = tmp_path / "absent_asr"  # not created
    embed_venv = tmp_path / "absent_embed"

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    results = doctor_mod._check_isolated_venvs()
    rows = {r.label: r for r in results}
    asr_row = rows["ASR venv"]
    embed_row = rows["Embed venv"]
    assert asr_row.status == _FAIL
    assert "tube-scout doctor --sync-isolated-venvs" in asr_row.detail
    assert embed_row.status == _FAIL
    assert "tube-scout doctor --sync-isolated-venvs" in embed_row.detail


# ---------------------------------------------------------------------------
# Main venv leak probe
# ---------------------------------------------------------------------------


def test_check_main_venv_leak_pass_when_torch_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`python -c 'import torch'` returns non-zero → PASS (no leak)."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _PASS

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="ModuleNotFoundError: No module named 'torch'"
        )

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_main_venv_leak()
    assert r.label == "Main venv leak"
    assert r.status == _PASS, r
    assert "NONE" in r.detail
    # Spec 024 T062: probe expanded to torch / faster_whisper /
    # sentence_transformers — the detail names all three.
    assert "torch" in r.detail
    assert "absent" in r.detail


def test_check_main_venv_leak_fail_when_torch_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`python -c 'import torch'` returns 0 → FAIL with remediation."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_main_venv_leak()
    assert r.status == _FAIL
    assert "uv sync" in r.detail, (
        "leak ERROR must point at the recovery command per contract line 58"
    )


# ---------------------------------------------------------------------------
# --sync-isolated-venvs flag wires through to ensure_*
# ---------------------------------------------------------------------------


def test_doctor_sync_isolated_venvs_flag_invokes_ensure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`tube-scout doctor --sync-isolated-venvs` calls ensure_asr_venv +
    ensure_embed_venv (force_resync=True) before running the checks."""
    from tube_scout.cli import doctor as doctor_mod

    calls: dict[str, bool] = {"asr": False, "embed": False}

    def fake_ensure_asr(*, force_resync: bool = False) -> Path:
        calls["asr"] = True
        return Path("/tmp/asr")

    def fake_ensure_embed(*, force_resync: bool = False) -> Path:
        calls["embed"] = True
        return Path("/tmp/embed")

    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ensure_asr_venv", fake_ensure_asr
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ensure_embed_venv", fake_ensure_embed
    )
    # Stub out the regular checks so the test focuses on the sync wiring.
    monkeypatch.setattr(doctor_mod, "_run_checks", lambda **kwargs: [])

    doctor_mod.doctor_command(
        verbose=False, exit_code=False, sync_isolated_venvs=True
    )

    assert calls["asr"] and calls["embed"]


# ---------------------------------------------------------------------------
# doctor exits non-zero when leak detected
# ---------------------------------------------------------------------------


def test_doctor_exits_nonzero_when_leak_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When `_check_main_venv_leak` returns FAIL and --exit-code is set,
    doctor must SystemExit(1)."""
    from tube_scout.cli import doctor as doctor_mod
    from tube_scout.cli.doctor import _FAIL, _CheckResult

    leak_fail = _CheckResult("Main venv leak", _FAIL, "LEAK detected")

    monkeypatch.setattr(
        doctor_mod, "_run_checks", lambda **kwargs: [leak_fail]
    )

    with pytest.raises(SystemExit) as ei:
        doctor_mod.doctor_command(
            verbose=False, exit_code=True, sync_isolated_venvs=False
        )
    assert ei.value.code == 1


# ---------------------------------------------------------------------------
# Detail format regex per contract lines 51-55
# ---------------------------------------------------------------------------


_ASR_DETAIL_RE = re.compile(
    r"^.+, faster-whisper [\w\.\-]+( / CUDA [\w\.\-]+)?$"
)
_EMBED_DETAIL_RE = re.compile(
    r"^.+, sentence-transformers [\w\.\-]+( / torch [\w\.\-]+)?$"
)
# Spec 024 T062: probe expanded to three modules — the PASS detail names
# all of them in the byte-stable ``"NONE (torch / faster_whisper /
# sentence_transformers all absent in <interpreter>)"`` form.
_LEAK_DETAIL_RE = re.compile(r"^NONE \(.*absent in .+\)")


def test_asr_detail_matches_contract_regex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asr_row.detail must follow `<venv>, faster-whisper X[ / CUDA Y]`."""
    from tube_scout.cli import doctor as doctor_mod

    asr_venv = tmp_path / "asr"
    asr_venv.mkdir()
    embed_venv = tmp_path / "embed"
    embed_venv.mkdir()
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.ASR_VENV_PATH", asr_venv
    )
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", embed_venv
    )

    def fake_run(cmd, **kwargs):
        joined = " ".join(cmd)
        if "faster_whisper" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="1.0.3\n", stderr="")
        if "sentence_transformers" in joined:
            return subprocess.CompletedProcess(cmd, 0, stdout="2.7.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    rows = {r.label: r for r in doctor_mod._check_isolated_venvs()}
    asr_row = rows["ASR venv"]
    embed_row = rows["Embed venv"]
    assert _ASR_DETAIL_RE.match(asr_row.detail), asr_row.detail
    assert _EMBED_DETAIL_RE.match(embed_row.detail), embed_row.detail


def test_leak_pass_detail_matches_contract_regex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """leak.detail must start with `NONE (torch absent in <path>)`."""
    from tube_scout.cli import doctor as doctor_mod

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    monkeypatch.setattr(doctor_mod, "subprocess", _FakeSubprocess(fake_run))

    r = doctor_mod._check_main_venv_leak()
    assert _LEAK_DETAIL_RE.match(r.detail), r.detail


# ---------------------------------------------------------------------------
# Spec 020 follow-up: GPU readiness rows ordering.
#
# The functional GPU probes for the isolated venvs MUST render between
# the venv-existence row and the next section:
#
#     ASR venv         …
#     ASR venv GPU     …   <-- new
#     Embed venv       …
#     Embed venv GPU   …   <-- new
#     Main venv leak   …
# ---------------------------------------------------------------------------


def test_run_checks_includes_gpu_rows_in_correct_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_run_checks` must emit the two GPU rows immediately after their
    corresponding venv-existence rows and before `Main venv leak`."""
    from tube_scout.cli import doctor as doctor_mod

    labels = [r.label for r in doctor_mod._run_checks(verbose=False)]
    # Required labels are all present
    for required in ("ASR venv", "ASR venv GPU", "Embed venv", "Embed venv GPU", "Main venv leak"):
        assert required in labels, f"missing row: {required!r} in {labels}"

    idx = {label: labels.index(label) for label in (
        "ASR venv", "ASR venv GPU", "Embed venv", "Embed venv GPU", "Main venv leak"
    )}
    # ASR venv GPU immediately follows ASR venv
    assert idx["ASR venv GPU"] == idx["ASR venv"] + 1, idx
    # Embed venv GPU immediately follows Embed venv
    assert idx["Embed venv GPU"] == idx["Embed venv"] + 1, idx
    # Main venv leak is after both GPU rows
    assert idx["Main venv leak"] > idx["Embed venv GPU"], idx


# ---------------------------------------------------------------------------
# Test helper: fake subprocess module wrapping a single .run callable.
#
# The doctor module imports `subprocess` at top-level; monkeypatching the
# attribute is the cleanest way to swap behavior without `with patch(...)`
# nesting across all subprocess.* surface (run, CompletedProcess, etc).
# ---------------------------------------------------------------------------


class _FakeSubprocess:
    """Minimal stand-in for the `subprocess` module.

    Forwards every attribute except ``run`` to the real subprocess
    module so callers can still use `subprocess.CompletedProcess`,
    `TimeoutExpired`, etc.
    """

    def __init__(self, fake_run):
        self._fake_run = fake_run

    def run(self, *args, **kwargs):
        return self._fake_run(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(subprocess, name)
