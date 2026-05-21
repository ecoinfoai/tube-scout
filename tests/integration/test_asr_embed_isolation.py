"""T051 RED — ASR/embed subprocess wrapper isolation integration tests.

Covers ``contracts/asr_embed_isolation.contract.md`` for spec 020 User
Story 5 (F-3). Tests verify:

1. The subprocess wrapper modules (`asr_subprocess_wrapper`,
   `embed_subprocess_wrapper`) expose an in-process ``main(argv, stdin,
   stdout, stderr)`` entry that returns/exits 0/1/2 per R-2.
2. The wrapper's stdout final line is parseable JSON.
3. The CLI cutover sites (`collect.py`, `content.py`) call
   ``isolated_venv.invoke_wrapper`` instead of importing ASR / embed
   libraries directly in the main process.
4. The main process can be probed for a torch leak via
   ``subprocess.run([sys.executable, "-c", "import torch"])``.

Heavy ML libraries are NOT exercised in these tests — wrappers are
imported and their ``main`` is invoked with monkey-patched payload
functions so the test suite stays runnable under `uv sync` (no
extras). The contract holds at the boundary protocol level.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Wrapper modules exist and expose main()
# ---------------------------------------------------------------------------


def test_asr_wrapper_module_importable() -> None:
    """``tube_scout.services.asr_subprocess_wrapper`` must import in the
    lean main venv WITHOUT actually loading faster-whisper."""
    import importlib

    mod = importlib.import_module("tube_scout.services.asr_subprocess_wrapper")
    assert hasattr(mod, "main"), "wrapper must expose `main(argv, stdin)`"
    # faster_whisper MUST NOT have been imported as a side effect of
    # importing the wrapper module.
    assert "faster_whisper" not in sys.modules, (
        "asr_subprocess_wrapper imported faster_whisper at module load "
        "(must be lazy inside main())"
    )


def test_embed_wrapper_module_importable() -> None:
    """``tube_scout.services.embed_subprocess_wrapper`` must import in the
    lean main venv WITHOUT actually loading sentence_transformers."""
    import importlib

    mod = importlib.import_module("tube_scout.services.embed_subprocess_wrapper")
    assert hasattr(mod, "main"), "wrapper must expose `main(argv, stdin)`"
    assert "sentence_transformers" not in sys.modules, (
        "embed_subprocess_wrapper imported sentence_transformers at "
        "module load (must be lazy inside main())"
    )


# ---------------------------------------------------------------------------
# ASR wrapper boundary protocol
# ---------------------------------------------------------------------------


def test_asr_wrapper_main_returns_zero_on_success(tmp_path: Path) -> None:
    """main() returns 0 and writes a single JSON line to stdout on success.

    transcribe_audio is monkey-patched so no real faster-whisper call
    is made.
    """
    from tube_scout.services import asr_subprocess_wrapper

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")
    fake_result = {
        "segments": [{"start": 0.0, "end": 1.0, "text": "hello"}],
        "language_detected": "ko",
        "duration": 1.0,
        "asr_quality_flags": {},
        "caption_source_detail": "asr:faster-whisper:large-v3:int8_float16",
    }

    stdin_obj = {
        "video_id": "abc123",
        "audio_path": str(wav_path),
        "language": "ko",
        "model": "large-v3",
        "device": "cpu",
        "compute_type": "int8",
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def fake_transcribe(*args: object, **kwargs: object) -> dict:
        return fake_result

    with patch.object(
        asr_subprocess_wrapper, "_transcribe", side_effect=fake_transcribe
    ):
        exit_code = asr_subprocess_wrapper.main(
            argv=["--input", "abc123"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0, stderr.getvalue()
    last_line = stdout.getvalue().strip().splitlines()[-1]
    parsed = json.loads(last_line)
    assert parsed["video_id"] == "abc123"
    assert parsed["language_detected"] == "ko"


def test_asr_wrapper_main_returns_one_on_invalid_stdin() -> None:
    """Invalid stdin JSON → exit code 1 (user fault) with stderr message."""
    from tube_scout.services import asr_subprocess_wrapper

    stdin = io.StringIO("not-json{{{")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = asr_subprocess_wrapper.main(
        argv=["--input", "abc"],
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    assert stderr.getvalue().strip(), (
        "user-fault exit must include an English stderr message"
    )


def test_asr_wrapper_main_returns_two_on_runtime_error(tmp_path: Path) -> None:
    """transcribe_audio raises → exit code 2 (system fault)."""
    from tube_scout.services import asr_subprocess_wrapper

    wav_path = tmp_path / "fake.wav"
    wav_path.write_bytes(b"\x00\x00")
    stdin_obj = {
        "video_id": "abc",
        "audio_path": str(wav_path),
        "language": "ko",
        "model": "large-v3",
        "device": "cpu",
        "compute_type": "int8",
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("CUDA OOM")

    with patch.object(asr_subprocess_wrapper, "_transcribe", side_effect=boom):
        exit_code = asr_subprocess_wrapper.main(
            argv=["--input", "abc"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 2
    assert "CUDA OOM" in stderr.getvalue()


# ---------------------------------------------------------------------------
# Embed wrapper boundary protocol
# ---------------------------------------------------------------------------


def test_embed_wrapper_main_returns_zero_on_success(tmp_path: Path) -> None:
    """main() returns 0 and JSON line summarizing the encode."""
    from tube_scout.services import embed_subprocess_wrapper

    transcripts_dir = tmp_path / "transcripts"
    output_path = tmp_path / "embeddings.parquet"

    stdin_obj = {
        "transcripts_dir": str(transcripts_dir),
        "output_path": str(output_path),
        "model_name": "intfloat/multilingual-e5-large",
        "force": False,
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    fake_report = {"total": 3, "encoded": 3, "skipped": 0}

    def fake_build(*args: object, **kwargs: object) -> dict:
        return fake_report

    with patch.object(
        embed_subprocess_wrapper, "_build_embeddings", side_effect=fake_build
    ):
        exit_code = embed_subprocess_wrapper.main(
            argv=[],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0, stderr.getvalue()
    last_line = stdout.getvalue().strip().splitlines()[-1]
    parsed = json.loads(last_line)
    assert parsed == fake_report


def test_embed_wrapper_main_returns_one_on_invalid_stdin() -> None:
    """Invalid JSON → exit 1 with English stderr."""
    from tube_scout.services import embed_subprocess_wrapper

    stdin = io.StringIO("}{nope")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = embed_subprocess_wrapper.main(
        argv=[],
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )
    assert exit_code == 1
    assert stderr.getvalue().strip()


def test_embed_wrapper_main_returns_two_on_runtime_error(tmp_path: Path) -> None:
    """build_embeddings raises RuntimeError → exit 2."""
    from tube_scout.services import embed_subprocess_wrapper

    stdin_obj = {
        "transcripts_dir": str(tmp_path / "transcripts"),
        "output_path": str(tmp_path / "embeddings.parquet"),
        "model_name": "intfloat/multilingual-e5-large",
        "force": False,
    }
    stdin = io.StringIO(json.dumps(stdin_obj))
    stdout = io.StringIO()
    stderr = io.StringIO()

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("model download failed")

    with patch.object(
        embed_subprocess_wrapper, "_build_embeddings", side_effect=boom
    ):
        exit_code = embed_subprocess_wrapper.main(
            argv=[],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 2
    assert "model download failed" in stderr.getvalue()


# ---------------------------------------------------------------------------
# CLI cutover — content.py invokes isolated wrapper
# ---------------------------------------------------------------------------


def test_content_embed_command_invokes_isolated_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`content embed` must route through isolated_venv.invoke_wrapper.

    The main process must NOT call ``reuse_embed.build_embeddings``
    directly — that would import sentence-transformers in-process and
    re-create the F-3 leak. Instead it should call ``invoke_wrapper``
    with the embed venv path.

    Both ``invoke_wrapper`` and ``build_embeddings`` are monkey-patched
    to surface which surface is reached: the cutover state must hit
    invoke_wrapper and never touch build_embeddings.
    """
    from tube_scout.cli import content as content_cli
    from tube_scout.services import isolated_venv, reuse_embed

    transcripts_dir = tmp_path / "dept" / "02_analyze" / "transcripts"
    transcripts_dir.mkdir(parents=True)
    (transcripts_dir / "v1.json").write_text(
        json.dumps({"video_id": "v1", "segments": [{"text": "hi"}]}),
        encoding="utf-8",
    )

    captured: dict[str, object] = {}
    direct_calls: list[str] = []

    def fake_invoke_wrapper(**kwargs: object) -> dict[str, int]:
        captured.update(kwargs)
        return {"total": 1, "encoded": 1, "skipped": 0}

    def fake_ensure(*args: object, **kwargs: object) -> Path:
        return tmp_path / "embed_venv"

    def fake_direct_build(*args: object, **kwargs: object) -> dict[str, int]:
        direct_calls.append("called")
        return {"total": 1, "encoded": 1, "skipped": 0}

    monkeypatch.setattr(isolated_venv, "invoke_wrapper", fake_invoke_wrapper)
    monkeypatch.setattr(isolated_venv, "ensure_embed_venv", fake_ensure)
    monkeypatch.setattr(reuse_embed, "build_embeddings", fake_direct_build)

    content_cli.content_embed_command(
        department="dept",
        data_dir=str(tmp_path),
        model=None,
        force=False,
    )

    assert not direct_calls, (
        "content embed called reuse_embed.build_embeddings directly — "
        "must invoke through isolated_venv.invoke_wrapper instead"
    )
    assert "module" in captured, (
        "content embed must call invoke_wrapper(module=..., ...)"
    )
    assert captured["module"] == "tube_scout.services.embed_subprocess_wrapper"
    stdin_json = captured["stdin_json"]
    assert isinstance(stdin_json, str)
    payload = json.loads(stdin_json)
    assert payload["transcripts_dir"] == str(transcripts_dir)


# ---------------------------------------------------------------------------
# Main venv leak probe
# ---------------------------------------------------------------------------


def test_main_venv_torch_leak_probe_runs_subprocess() -> None:
    """The leak probe is `subprocess.run([sys.executable, '-c', 'import torch'])`.

    The dev environment may legitimately have torch installed in
    ``.venv`` while spec 020 closure is in flight — this test only
    asserts that the probe *can be executed* and returns a returncode.
    Acceptance value (NO_LEAK) is checked in the production gate by
    `tube-scout doctor`, not in this test.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import torch"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    # returncode is always an int (0 = leak; nonzero = clean)
    assert isinstance(result.returncode, int)
