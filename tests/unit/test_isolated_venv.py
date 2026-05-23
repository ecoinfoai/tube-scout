"""T008 RED — isolated_venv helper unit tests.

Covers research.md R-1 (`uv sync --extra ... --no-default-groups`
operation) and R-2 (subprocess boundary protocol: stdout JSON line +
exit code 0/1/2). Subprocess and filesystem are mocked — no real `uv`
invocation or venv creation.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _make_completed(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> MagicMock:
    proc = MagicMock(spec=subprocess.CompletedProcess)
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


# ---------------------------------------------------------------------------
# ensure_asr_venv / ensure_embed_venv
# ---------------------------------------------------------------------------


def test_ensure_asr_venv_returns_path_when_dir_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """venv directory already present → no subprocess call, returns path."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "asr_venv"
    venv.mkdir()
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", venv)

    with patch("subprocess.run") as mocked_run:
        result = isolated_venv.ensure_asr_venv()

    assert result == venv
    mocked_run.assert_not_called()


def test_ensure_asr_venv_creates_when_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """venv directory absent → calls uv sync with --extra asr --no-default-groups."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "asr_venv"  # not created
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", venv)

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        venv.mkdir(parents=True)
        return _make_completed(returncode=0)

    with patch("subprocess.run", side_effect=fake_run):
        result = isolated_venv.ensure_asr_venv()

    assert result == venv
    cmd = captured["cmd"]
    assert "uv" in cmd
    assert "sync" in cmd
    assert "--extra" in cmd
    assert "asr" in cmd
    assert "--no-default-groups" in cmd
    env = captured["kwargs"]["env"]
    assert "PATH" in env, (
        "Subprocess env must inherit parent PATH so 'uv' binary is locatable"
    )
    assert env["UV_PROJECT_ENVIRONMENT"] == str(venv)


def test_ensure_asr_venv_force_resync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """force_resync=True → calls subprocess even when dir exists."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "asr_venv"
    venv.mkdir()
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", venv)

    # Spec 022 T015/T016: the atomic-swap install lays the new venv
    # down at ``<path>.new`` first, then renames into place. The unit
    # test stub for ``_run_uv_sync`` has to mirror that filesystem
    # effect because ``os.rename`` requires the source to exist.
    def _fake_install(venv_path: Path, _extra: str) -> None:
        venv_path.mkdir(parents=True, exist_ok=True)
        (venv_path / "pyvenv.cfg").write_text("# fake\n", encoding="utf-8")

    monkeypatch.setattr(isolated_venv, "_run_uv_sync", _fake_install)
    with patch("subprocess.run", return_value=_make_completed(returncode=0)):
        result = isolated_venv.ensure_asr_venv(force_resync=True)

    assert result == venv
    assert (venv / "pyvenv.cfg").exists(), (
        "force_resync must leave the new venv at the canonical path"
    )


def test_ensure_asr_venv_raises_on_uv_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """uv sync exits non-zero → RuntimeError with stderr."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "asr_venv"
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", venv)

    failed = _make_completed(returncode=1, stderr="uv: lockfile out of date\n")
    with patch("subprocess.run", return_value=failed):
        with pytest.raises(RuntimeError) as exc_info:
            isolated_venv.ensure_asr_venv()

    assert "uv" in str(exc_info.value).lower() or "lockfile" in str(exc_info.value)


def test_ensure_embed_venv_uses_embed_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_embed_venv mirrors asr variant but with --extra embed."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "embed_venv"
    monkeypatch.setattr(isolated_venv, "EMBED_VENV_PATH", venv)

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        venv.mkdir(parents=True)
        return _make_completed(returncode=0)

    with patch("subprocess.run", side_effect=fake_run):
        result = isolated_venv.ensure_embed_venv()

    assert result == venv
    cmd = captured["cmd"]
    assert "embed" in cmd
    assert "--extra" in cmd
    assert "--no-default-groups" in cmd
    env = captured["kwargs"]["env"]
    assert "PATH" in env, (
        "Subprocess env must inherit parent PATH so 'uv' binary is locatable"
    )
    assert env["UV_PROJECT_ENVIRONMENT"] == str(venv)


def test_run_uv_sync_does_not_clobber_parent_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: env= must not replace parent env; PATH/HOME must survive."""
    from tube_scout.services import isolated_venv

    monkeypatch.setenv("CUSTOM_MARKER", "marker_value")

    captured: dict = {}

    def fake_run(*args, **kwargs):
        captured["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout="", stderr=""
        )

    venv = tmp_path / "asr"
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr(isolated_venv, "ASR_VENV_PATH", venv)

    isolated_venv.ensure_asr_venv(force_resync=True)

    env = captured["env"]
    assert env is not None
    assert env.get("CUSTOM_MARKER") == "marker_value", "Parent env must be inherited"
    assert "PATH" in env, "PATH must survive"
    assert env["UV_PROJECT_ENVIRONMENT"] == str(venv), "venv override must apply"


# ---------------------------------------------------------------------------
# invoke_wrapper
# ---------------------------------------------------------------------------


def test_invoke_wrapper_success_returns_parsed_json(tmp_path: Path) -> None:
    """exit=0 + JSON stdout line → returns dict."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    completed = _make_completed(returncode=0, stdout='{"result":"ok","count":3}\n')
    with patch("subprocess.run", return_value=completed):
        result = isolated_venv.invoke_wrapper(
            venv_path=venv,
            module="tube_scout.services.fake_wrapper",
            stdin_json='{"video_id":"abc"}',
            timeout=10.0,
        )

    assert result == {"result": "ok", "count": 3}


def test_invoke_wrapper_invokes_venv_python_directly(tmp_path: Path) -> None:
    """argv: <venv>/bin/python -m <module> (spec 022 F11, no uv-run wrap).

    Spec 022 F11 — wrapping with ``uv run --project <main_repo>`` makes
    uv re-resolve from the main pyproject.toml/uv.lock and silently
    switches sys.path back to the lean main ``.venv``, which omits
    sentence-transformers / faster-whisper per invariant §5 — the
    wrapper module then ImportError's on its first heavy import and the
    operator sees a misleading "sentence-transformers is required"
    message. The fix is to invoke the isolated venv's python directly,
    mirroring the ``cli/doctor.py::_check_embed_venv_heavy`` pattern
    that is already known to load the model successfully.
    """
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _make_completed(returncode=0, stdout='{"ok":true}\n')

    with patch("subprocess.run", side_effect=fake_run):
        isolated_venv.invoke_wrapper(
            venv_path=venv,
            module="tube_scout.services.asr_subprocess_wrapper",
            stdin_json='{"video_id":"abc"}',
            timeout=120.0,
        )

    cmd = captured["cmd"]
    # spec 022 F11: direct invocation, no uv-run wrap.
    assert cmd[0] == str(venv / "bin" / "python"), (
        f"expected venv python as cmd[0], got {cmd[0]!r}"
    )
    assert cmd[1] == "-m"
    assert cmd[2] == "tube_scout.services.asr_subprocess_wrapper"
    assert len(cmd) == 3, f"expected len(cmd)==3, got {len(cmd)}: {cmd!r}"
    assert "uv" not in cmd, "uv-run wrapping must not reappear (spec 022 F11)"
    assert "--project" not in cmd

    kwargs = captured["kwargs"]
    assert kwargs.get("text") is True
    assert kwargs.get("capture_output") is True
    assert kwargs.get("input") == '{"video_id":"abc"}'
    assert kwargs.get("timeout") == 120.0


def test_invoke_wrapper_user_fault_raises_valueerror(tmp_path: Path) -> None:
    """exit=1 (user fault) → ValueError with stderr."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    completed = _make_completed(
        returncode=1, stdout="", stderr="invalid input: video_id missing\n"
    )
    with patch("subprocess.run", return_value=completed):
        with pytest.raises(ValueError) as exc_info:
            isolated_venv.invoke_wrapper(
                venv_path=venv,
                module="tube_scout.services.fake",
                stdin_json="{}",
                timeout=10.0,
            )

    assert "invalid input" in str(exc_info.value)


def test_invoke_wrapper_system_fault_raises_runtimeerror(tmp_path: Path) -> None:
    """exit=2 (system fault) → RuntimeError with stderr."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    completed = _make_completed(
        returncode=2, stdout="", stderr="CUDA initialization failed\n"
    )
    with patch("subprocess.run", return_value=completed):
        with pytest.raises(RuntimeError) as exc_info:
            isolated_venv.invoke_wrapper(
                venv_path=venv,
                module="tube_scout.services.fake",
                stdin_json="{}",
                timeout=10.0,
            )

    assert "CUDA" in str(exc_info.value)


def test_invoke_wrapper_other_nonzero_raises_runtimeerror_with_code(
    tmp_path: Path,
) -> None:
    """exit=137 (SIGKILL etc) → RuntimeError mentions code + stderr."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    completed = _make_completed(returncode=137, stdout="", stderr="killed\n")
    with patch("subprocess.run", return_value=completed):
        with pytest.raises(RuntimeError) as exc_info:
            isolated_venv.invoke_wrapper(
                venv_path=venv,
                module="tube_scout.services.fake",
                stdin_json="{}",
                timeout=10.0,
            )

    msg = str(exc_info.value)
    assert "137" in msg
    assert "killed" in msg


def test_invoke_wrapper_timeout_raises_timeouterror(tmp_path: Path) -> None:
    """subprocess.TimeoutExpired → TimeoutError with the timeout value."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    expired = subprocess.TimeoutExpired(cmd=["uv"], timeout=5.0)
    with patch("subprocess.run", side_effect=expired):
        with pytest.raises(TimeoutError) as exc_info:
            isolated_venv.invoke_wrapper(
                venv_path=venv,
                module="tube_scout.services.fake",
                stdin_json="{}",
                timeout=5.0,
            )

    assert "5" in str(exc_info.value)


def test_invoke_wrapper_parses_last_stdout_line(tmp_path: Path) -> None:
    """Multi-line stdout: only the LAST line is treated as the result JSON."""
    from tube_scout.services import isolated_venv

    venv = tmp_path / "venv"
    venv.mkdir()

    multi = (
        "starting wrapper\n"
        '{"event":"progress","ratio":0.5}\n'
        '{"result":"done","video_id":"abc"}\n'
    )
    completed = _make_completed(returncode=0, stdout=multi)
    with patch("subprocess.run", return_value=completed):
        result = isolated_venv.invoke_wrapper(
            venv_path=venv,
            module="tube_scout.services.fake",
            stdin_json="{}",
            timeout=10.0,
        )

    assert result == {"result": "done", "video_id": "abc"}
