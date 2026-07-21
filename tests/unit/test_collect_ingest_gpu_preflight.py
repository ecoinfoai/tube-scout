"""P3-b (0.7.2 fix) — GPU ingest preflight gate.

Handoff ecoinfonix P3-b: `collect ingest` with a GPU ASR preset must fail fast
when the CUDA libraries are not resolvable on LD_LIBRARY_PATH (i.e. running
outside the `.#gpu` devShell), instead of silently producing zero transcripts.
A CPU preset skips the gate.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
import typer


def _ld_result(status: str):
    from tube_scout.cli.doctor import _CheckResult

    return _CheckResult("LD_LIBRARY_PATH (CUDA)", status, "probe", "")


def test_preflight_gpu_aborts_when_cuda_unresolvable() -> None:
    """GPU preset + non-PASS LD check → typer.Exit(1)."""
    from tube_scout.cli import collect
    from tube_scout.cli.doctor import _WARN

    with patch(
        "tube_scout.cli.doctor._check_ld_library_path", return_value=_ld_result(_WARN)
    ):
        with pytest.raises(typer.Exit) as exc:
            collect._preflight_gpu_libraries("gpu-quantized")

    assert exc.value.exit_code == 1


def test_preflight_cpu_preset_skips_gate() -> None:
    """A CPU preset never gates, even when CUDA libs are absent."""
    from tube_scout.cli import collect
    from tube_scout.cli.doctor import _FAIL

    with patch(
        "tube_scout.cli.doctor._check_ld_library_path", return_value=_ld_result(_FAIL)
    ):
        # Must return without raising.
        collect._preflight_gpu_libraries("cpu")


def test_preflight_gpu_passes_when_cuda_resolvable() -> None:
    """GPU preset + PASS LD check → no abort."""
    from tube_scout.cli import collect
    from tube_scout.cli.doctor import _PASS

    with patch(
        "tube_scout.cli.doctor._check_ld_library_path", return_value=_ld_result(_PASS)
    ):
        collect._preflight_gpu_libraries("gpu-native")


def test_preflight_invalid_preset_defers_to_downstream() -> None:
    """An unknown preset name is not gated here (downstream reports it)."""
    from tube_scout.cli import collect

    # Should not raise typer.Exit — resolve_preset ValueError is swallowed.
    collect._preflight_gpu_libraries("no-such-preset")
