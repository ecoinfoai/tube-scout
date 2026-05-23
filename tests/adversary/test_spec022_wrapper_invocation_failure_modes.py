"""Adversary — WrapperInvocationFailureModes (spec 022 T009 / FR-001 boundary).

Motivation
----------
``isolated_venv.invoke_wrapper`` runs the wrapper subprocess and parses
the LAST non-empty stdout line as JSON. The error-handling boundary is:

  - exit 0 + empty stdout → ``RuntimeError("produced no stdout JSON line")``.
  - exit 0 + last line not JSON → ``RuntimeError("stdout last line was not JSON")``.
  - exit 0 + last line is a JSON scalar/list (not an object) →
    ``RuntimeError("returned non-object JSON")``.
  - exit 1 → ``ValueError("user fault")`` with stderr forwarded.
  - exit 2 → ``RuntimeError("system fault")`` with stderr forwarded.
  - other exit → ``RuntimeError("exited N")`` with stderr forwarded.
  - timeout → ``TimeoutError("did not complete within Ns")``.

The contract is "exit codes follow the Rust-worker convention (0 = success,
1 = user fault, 2 = system fault)". This adversary probes each path.

CLI side: ``content_embed_command`` translates ``(ValueError, FileNotFoundError)``
to ``Exit(2)`` and ``(RuntimeError, TimeoutError)`` to ``Exit(2)`` —
both go to ``Exit(2)`` but with different rendered prefixes
("Embedding build failed" vs "Embedding wrapper system fault"). The
spec 022 wave did NOT change those branches, so we just verify the
existing surface still works after the env-inject patch.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from tube_scout.cli.content import content_app
from tube_scout.services import isolated_venv

runner = CliRunner()


def _make_transcript(transcripts_dir: Path, video_id: str) -> None:
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "video_id": video_id,
        "source": "asr:faster-whisper:large-v3:int8_float16",
        "language": "ko",
        "duration": 60.0,
        "segments": [{"start": 0.0, "end": 30.0, "text": "hi"}],
    }
    (transcripts_dir / f"{video_id}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


@pytest.fixture
def fake_embed_venv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    venv_dir = tmp_path / "venvs" / "embed"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "python").write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(
        "tube_scout.services.isolated_venv.EMBED_VENV_PATH", venv_dir
    )
    return venv_dir


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_wrapper_exit_0_with_empty_stdout_raises_runtime_error(
    fake_embed_venv: Path,
    tmp_path: Path,
) -> None:
    """exit 0 + empty stdout must NOT be misinterpreted as success."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(0, stdout="", stderr=""),
    ):
        with pytest.raises(RuntimeError, match="no stdout JSON line"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_exit_0_with_non_json_last_line_raises(
    fake_embed_venv: Path,
) -> None:
    """exit 0 + garbage last line must NOT be misinterpreted."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(0, stdout="progress 50%\nDONE\n"),
    ):
        with pytest.raises(RuntimeError, match="not JSON"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_exit_0_with_json_scalar_last_line_raises(
    fake_embed_venv: Path,
) -> None:
    """exit 0 + JSON scalar (e.g. ``42``) must be rejected — wrappers
    must return an object."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(0, stdout="42\n"),
    ):
        with pytest.raises(RuntimeError, match="non-object JSON"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_user_fault_exit_1_raises_value_error_with_stderr(
    fake_embed_venv: Path,
) -> None:
    """exit 1 → ``ValueError`` with stderr forwarded verbatim."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(1, stderr="user gave bad input\n"),
    ):
        with pytest.raises(ValueError, match="user fault.*bad input"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_system_fault_exit_2_raises_runtime_error(
    fake_embed_venv: Path,
) -> None:
    """exit 2 → ``RuntimeError`` with stderr forwarded."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(2, stderr="CUDA OOM\n"),
    ):
        with pytest.raises(RuntimeError, match="system fault.*CUDA OOM"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_unknown_exit_137_raises_runtime_error_with_code(
    fake_embed_venv: Path,
) -> None:
    """SIGKILL-style exit (137) must surface the code in the error."""
    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        return_value=_completed(137, stderr="killed by OOM\n"),
    ):
        with pytest.raises(RuntimeError, match="exited 137"):
            isolated_venv.invoke_wrapper(
                venv_path=fake_embed_venv,
                module="tube_scout.fake",
                stdin_json="{}",
                timeout=5,
                env=None,
            )


def test_wrapper_timeout_surface_at_cli_layer_exits_2(
    fake_embed_venv: Path,
    tmp_path: Path,
) -> None:
    """The CLI layer must translate ``TimeoutError`` to ``Exit(2)`` with
    the 'system fault' prefix — exit 0 would silently swallow the
    timeout."""
    data_dir = tmp_path / "data"
    _make_transcript(data_dir / "nursing" / "02_analyze" / "transcripts", "vid_00001")

    def _hang(*_args, **kwargs):  # noqa: ANN002, ANN003
        raise subprocess.TimeoutExpired(
            cmd=["uv", "run"], timeout=kwargs.get("timeout", 60)
        )

    with patch(
        "tube_scout.services.isolated_venv.subprocess.run",
        side_effect=_hang,
    ):
        result = runner.invoke(
            content_app,
            ["embed", "--department", "nursing", "--data-dir", str(data_dir)],
        )

    assert result.exit_code == 2, (
        f"timeout must surface exit 2; got {result.exit_code}\n"
        f"output={result.output}"
    )
    # The CLI layer prefixes the message; either "system fault" or
    # "wrapper" should appear so the operator knows where the failure
    # came from.
    lower = result.output.lower()
    assert "system fault" in lower or "wrapper" in lower or "timeout" in lower, (
        f"timeout output must reference the failure surface; got {result.output!r}"
    )
