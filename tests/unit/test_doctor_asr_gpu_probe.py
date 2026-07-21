"""P3-a (0.7.2 fix) — ASR GPU probe must force a real cuBLAS dlopen.

Handoff ecoinfonix P3-a: device enumeration alone is a false-PASS. Outside the
`.#gpu` devShell, ctranslate2 reports a CUDA device while faster-whisper still
fails to dlopen libcublas — producing zero transcripts while fingerprints
succeed. The GPU probe must load a model on device='cuda' and FAIL on dlopen
errors with `.#gpu` guidance.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch


def test_asr_gpu_probe_source_forces_cuda_model_load() -> None:
    """The probe source must instantiate a WhisperModel on device='cuda'."""
    from tube_scout.cli.doctor import _ASR_GPU_PROBE_SRC

    assert "WhisperModel" in _ASR_GPU_PROBE_SRC
    assert "device='cuda'" in _ASR_GPU_PROBE_SRC


def test_asr_gpu_probe_source_forces_inference_not_just_model_load() -> None:
    """The probe must run a real inference, not merely construct the model.

    CTranslate2 defers the cuBLAS/cuDNN dlopen from ``WhisperModel.__init__``
    to the first ``encode()``. A probe that only constructs the model
    false-PASSes outside ``.#gpu`` (verified on RTX 2070, 2026-07-21): the
    model loads while a subsequent ``transcribe`` raises
    ``libcublas.so.12 not found``. The source must therefore force one tiny
    inference so the probe predicts actual ASR behavior.
    """
    from tube_scout.cli.doctor import _ASR_GPU_PROBE_SRC

    assert "transcribe" in _ASR_GPU_PROBE_SRC


def test_asr_gpu_probe_fails_on_cublas_dlopen_error(tmp_path: Path) -> None:
    """A cuBLAS dlopen failure must map to FAIL with GPU-devShell guidance."""
    from tube_scout.cli import doctor
    from tube_scout.services import isolated_venv

    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python").write_text("")

    fail = MagicMock(spec=subprocess.CompletedProcess)
    fail.returncode = 1
    fail.stderr = (
        "RuntimeError: Library libcublas.so.12 is not found or cannot be loaded"
    )
    fail.stdout = ""

    with patch.object(isolated_venv, "ASR_VENV_PATH", tmp_path), patch(
        "subprocess.run", return_value=fail
    ):
        result = doctor._probe_asr_venv_gpu()

    assert result.status == doctor._FAIL
    assert ".#gpu" in result.detail
