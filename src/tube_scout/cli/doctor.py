"""Environment diagnostics command — tube-scout doctor (F-12).

E-2.a/D-1.b/ADV-28/C-4/ADV-9/10/ADV-31: checks Python interpreter, Nix devShell,
faster-whisper import, LD_LIBRARY_PATH CUDA presence, external binaries,
GPU visibility, and sqlite3 version baseline.

Spec 020 F-3 / T057 extends the report with three runtime-consistency
lines (per ``contracts/asr_embed_isolation.contract.md`` lines 51–58):

- ``ASR venv``    — existence + ``faster-whisper`` version probe inside
                    ``~/.cache/tube-scout/venvs/asr``.
- ``Embed venv``  — same for ``sentence-transformers`` inside the embed
                    isolated venv.
- ``Main venv leak`` — ``import torch`` MUST fail in the lean main
                       ``.venv`` (NONE = good, FAIL = run ``uv sync``
                       without ML extras).

``--sync-isolated-venvs`` re-runs ``isolated_venv.ensure_*`` with
``force_resync=True`` before the report so operators can heal a
broken or missing isolated venv in one command.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import NamedTuple

import typer
from rich.console import Console
from rich.table import Table

_console = Console()

_PASS = "[green]PASS[/green]"
_WARN = "[yellow]WARN[/yellow]"
_FAIL = "[red]FAIL[/red]"


class _CheckResult(NamedTuple):
    label: str
    status: str  # _PASS / _WARN / _FAIL
    detail: str
    verbose_detail: str = ""  # shown only with --verbose


def _check_python() -> _CheckResult:
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    return _CheckResult(
        "Python interpreter",
        _PASS,
        f"{ver} — {sys.executable}",
    )


def _check_nix_shell() -> _CheckResult:
    nix_val = os.environ.get("IN_NIX_SHELL", "")
    profile = os.environ.get("NIX_DEVELOP_PROFILE", "")
    if nix_val:
        detail = f"IN_NIX_SHELL={nix_val!r}"
        if profile:
            detail += f", NIX_DEVELOP_PROFILE={profile[:60]}"
        return _CheckResult("devShell (Nix)", _PASS, detail)
    return _CheckResult(
        "devShell (Nix)",
        _WARN,
        "IN_NIX_SHELL not set — run inside 'nix develop'",
    )


# Legacy in-process probes for ``faster_whisper`` and ``torch.cuda`` were
# removed in spec 020 (F-3). They directed operators to ``uv sync
# --extra asr`` / ``--extra ml-sentiment``, which would have re-injected
# the heavy ML stack into the lean main venv and broken Consistency
# Invariant §5. The authoritative replacements are ``ASR venv`` /
# ``Embed venv`` / ``Main venv leak`` rows produced by
# :func:`_check_isolated_venvs` and :func:`_check_main_venv_leak`.


# F-12 followup (2026-05-17 audit v3 incident): the 4 shared libraries
# faster-whisper / CTranslate2 dlopen at first GPU model load. Each MUST
# resolve via LD_LIBRARY_PATH or the process raises a generic
# RuntimeError. Keep this list in sync with the flake.nix gpuLibPath
# comment block.
_F12_TARGET_CUDA_LIBS: tuple[str, ...] = (
    "libcudnn.so.9",
    "libnvrtc.so.12",
    "libcublas.so.12",
    "libcudart.so.12",
)

_F12_CUDA_KEYWORDS: tuple[str, ...] = (
    "cuda",
    "cudnn",
    "cublas",
    "cudart",
    "nvcuda",
)


def _check_ld_library_path() -> _CheckResult:
    ld = os.environ.get("LD_LIBRARY_PATH", "")
    if not ld:
        return _CheckResult(
            "LD_LIBRARY_PATH (CUDA)",
            _WARN,
            "(unset)",
            "",
        )

    cuda_paths = [
        p
        for p in ld.split(":")
        if p and any(k in p.lower() for k in _F12_CUDA_KEYWORDS)
    ]
    if not cuda_paths:
        return _CheckResult(
            "LD_LIBRARY_PATH (CUDA)",
            _WARN,
            "set but no cuda/cudnn/cublas entry found",
            ld[:200],
        )

    # F-1 follow-up: keyword match alone is the false-PASS trap. Verify
    # that each target .so actually exists somewhere in cuda_paths.
    found: dict[str, str] = {}
    missing: list[str] = []
    for lib in _F12_TARGET_CUDA_LIBS:
        hit = next(
            (p for p in cuda_paths if os.path.isfile(os.path.join(p, lib))),
            None,
        )
        if hit is not None:
            found[lib] = hit
        else:
            missing.append(lib)

    empty_paths = [
        p
        for p in cuda_paths
        if not any(
            os.path.isfile(os.path.join(p, lib)) for lib in _F12_TARGET_CUDA_LIBS
        )
    ]

    total = len(_F12_TARGET_CUDA_LIBS)
    found_count = len(found)
    summary = f"{found_count}/{total} CUDA libs resolvable"
    if missing:
        summary += f" (missing: {', '.join(missing)})"

    verbose_parts = [
        "found: " + (", ".join(sorted(found)) if found else "(none)"),
    ]
    if missing:
        verbose_parts.append("missing: " + ", ".join(missing))
    if empty_paths:
        verbose_parts.append("empty cuda paths: " + ", ".join(empty_paths))
    verbose_detail = " | ".join(verbose_parts)

    if found_count == total:
        status = _PASS
    elif found_count == 0:
        status = _FAIL
    else:
        status = _WARN

    return _CheckResult(
        "LD_LIBRARY_PATH (CUDA)",
        status,
        summary,
        verbose_detail,
    )


def _check_which(cmd: str) -> _CheckResult:
    path = shutil.which(cmd)
    if path:
        return _CheckResult(f"which {cmd}", _PASS, path)
    return _CheckResult(f"which {cmd}", _FAIL, "not found — install via nix/system")


def _check_nvidia_smi(*, verbose: bool = False) -> _CheckResult:
    path = shutil.which("nvidia-smi")
    if not path:
        return _CheckResult("nvidia-smi", _WARN, "not found — GPU may be absent")
    if verbose:
        import subprocess

        try:
            out = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total",
                    "--format=csv,noheader",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            first_line = (
                out.stdout.strip().splitlines()[0] if out.stdout.strip() else ""
            )
            return _CheckResult("nvidia-smi", _PASS, path, first_line)
        except Exception as exc:
            return _CheckResult("nvidia-smi", _WARN, path, f"query failed: {exc}")
    return _CheckResult("nvidia-smi", _PASS, path)


def _check_sqlite_version() -> _CheckResult:
    vi = sqlite3.sqlite_version_info
    ver_str = ".".join(str(x) for x in vi)
    if vi >= (3, 35, 0):
        return _CheckResult("sqlite3 version", _PASS, ver_str)
    return _CheckResult(
        "sqlite3 version",
        _FAIL,
        f"{ver_str} — ≥3.35.0 required (RETURNING clause, F-18 baseline)",
    )


def _probe_isolated_venv_version(
    venv_path: object, import_target: str, package_label: str, extra: str
) -> _CheckResult:
    """Probe one isolated venv: dir exists + library import returns version.

    Args:
        venv_path: Path-like to the isolated venv directory.
        import_target: Python module name to import inside the venv
            (e.g. ``"faster_whisper"``).
        package_label: Human-readable name written in the OK detail
            (e.g. ``"faster-whisper"``).
        extra: pyproject extra group that needs to be installed
            (e.g. ``"asr"`` → ``uv sync --extra asr``).

    Returns:
        A ``_CheckResult`` whose ``label`` is the spec 020 row name
        (``"ASR venv"`` / ``"Embed venv"``), with ``status`` set to
        ``_PASS`` on a successful version probe and ``_FAIL`` when
        either the venv directory is absent or the import fails.
    """
    label = "ASR venv" if extra == "asr" else "Embed venv"
    from pathlib import Path  # noqa: PLC0415  (defer to runtime so tests can patch)

    vp = Path(str(venv_path))
    if not vp.exists():
        return _CheckResult(
            label,
            _FAIL,
            f"absent at {vp} — run `tube-scout doctor --sync-isolated-venvs` "
            "(creates the isolated venv; preserves main .venv lean per Invariant §5)",
        )
    # bin/python existence is implied by a successful subprocess return.
    # OSError on missing interpreter is captured in the except branch
    # below — collapsing the pre-check avoids a redundant filesystem
    # round-trip and lets monkeypatched fake_run shortcut for tests.
    python_bin = vp / "bin" / "python"

    try:
        result = subprocess.run(
            [
                str(python_bin),
                "-c",
                f"import {import_target}; print({import_target}.__version__)",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return _CheckResult(
            label,
            _FAIL,
            f"probe failed: {exc}",
            f"venv={vp}",
        )

    if result.returncode != 0:
        return _CheckResult(
            label,
            _FAIL,
            f"{import_target} import failed inside {vp} — run "
            "`tube-scout doctor --sync-isolated-venvs`",
            result.stderr.strip()[:300],
        )

    version = result.stdout.strip().splitlines()[0] if result.stdout.strip() else "?"
    return _CheckResult(
        label,
        _PASS,
        f"{vp}, {package_label} {version}",
    )


# P3-a (0.7.2): device enumeration alone is a false-PASS — ctranslate2 can
# report a CUDA device while faster-whisper still fails to dlopen libcublas
# outside the GPU devShell, silently producing zero transcripts. Force a real
# cuBLAS/cuDNN load so this probe predicts actual ASR behavior (handoff
# ecoinfonix P3-a; CLAUDE.md Consistency Invariant §1 / audit v3 F-1 class).
_ASR_GPU_PROBE_SRC = (
    "import ctranslate2\n"
    "dc = ctranslate2.get_cuda_device_count()\n"
    "cts = ctranslate2.get_supported_compute_types('cuda') if dc > 0 else []\n"
    "if dc > 0:\n"
    "    import numpy as np\n"
    "    from faster_whisper import WhisperModel\n"
    "    m = WhisperModel('tiny', device='cuda', compute_type='int8')\n"
    # WhisperModel.__init__ does NOT dlopen cuBLAS/cuDNN — CTranslate2 defers
    # that to the first encode(). Constructing the model alone therefore
    # false-PASSes outside .#gpu (verified RTX 2070, 2026-07-21). Force one
    # tiny inference on 1s of silence so the probe fails here, not days later
    # in ingest, when libcublas is unresolvable (handoff ecoinfonix P3-a).
    "    list(m.transcribe(np.zeros(16000, dtype=np.float32))[0])\n"
    "print(dc, *cts)\n"
)


def _probe_asr_venv_gpu() -> _CheckResult:
    """Probe functional CUDA usability from inside the ASR isolated venv.

    Spec 020 follow-up: ``ASR venv`` row only proves that
    ``ctranslate2`` / ``faster-whisper`` import successfully. This probe
    additionally confirms that the GPU is *usable* by the same
    interpreter that will actually run ASR — it loads a ``tiny`` model on
    ``device='cuda'`` to force the cuBLAS/cuDNN dlopen rather than merely
    enumerating devices (handoff P3-a). Runs a one-shot python in
    ``~/.cache/tube-scout/venvs/asr/bin/python`` to avoid leaking heavy
    ML imports into the main venv (spec 020 F-3).

    Returns:
        ``_CheckResult`` with label ``"ASR venv GPU"``. PASS when a CUDA
        device is visible and the model loads on it; WARN when 0 devices
        (CPU-only fallback); FAIL on import/dlopen error (with ``.#gpu``
        guidance), timeout, or unparseable stdout.
    """
    from pathlib import Path  # noqa: PLC0415

    from tube_scout.services import isolated_venv  # noqa: PLC0415

    label = "ASR venv GPU"
    vp = Path(str(isolated_venv.ASR_VENV_PATH))
    if not vp.exists():
        return _CheckResult(
            label,
            _FAIL,
            f"absent — run `tube-scout doctor --sync-isolated-venvs` ({vp})",
        )
    python_bin = vp / "bin" / "python"

    try:
        result = subprocess.run(
            [str(python_bin), "-c", _ASR_GPU_PROBE_SRC],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return _CheckResult(label, _WARN, "probe timeout", f"venv={vp}")
    except OSError as exc:
        return _CheckResult(label, _FAIL, f"probe failed: {exc}", f"venv={vp}")

    if result.returncode != 0:
        err = result.stderr.strip()
        stderr_tail = err.splitlines()[-1] if err else "?"
        return _CheckResult(
            label,
            _FAIL,
            (
                f"GPU model load failed (import or cuBLAS/cuDNN dlopen): "
                f"{stderr_tail[:160]} — run inside the GPU devShell "
                "(`nix develop .#gpu`) so LD_LIBRARY_PATH resolves the CUDA libs"
            ),
            result.stderr.strip()[:500],
        )

    stdout = result.stdout.strip()
    parts = stdout.split()
    if not parts:
        return _CheckResult(label, _WARN, "probe output unparseable", stdout[:200])
    try:
        device_count = int(parts[0])
    except ValueError:
        return _CheckResult(label, _WARN, "probe output unparseable", stdout[:200])

    compute_types = parts[1:]
    if device_count == 0:
        return _CheckResult(
            label,
            _WARN,
            "no CUDA device visible from asr venv (CPU-only fallback)",
        )
    ct_summary = ", ".join(compute_types[:4]) if compute_types else "?"
    return _CheckResult(
        label,
        _PASS,
        f"CUDA device count = {device_count}, compute_types: {ct_summary}",
    )


def _probe_embed_venv_gpu() -> _CheckResult:
    """Probe functional CUDA visibility from inside the embed isolated venv.

    Spec 020 follow-up: ``Embed venv`` row only proves the
    ``sentence-transformers`` import. This probe additionally confirms
    that ``torch.cuda.is_available()`` returns ``True`` for the same
    interpreter, with a real device name. Runs a one-line python in
    ``~/.cache/tube-scout/venvs/embed/bin/python`` so the main process
    never imports torch (spec 020 F-3).

    Returns:
        ``_CheckResult`` with label ``"Embed venv GPU"``. PASS when
        ``torch.cuda.is_available()`` and ``device_count > 0``; WARN
        when CUDA is not available; FAIL on import error, timeout, or
        unparseable stdout.
    """
    from pathlib import Path  # noqa: PLC0415

    from tube_scout.services import isolated_venv  # noqa: PLC0415

    label = "Embed venv GPU"
    vp = Path(str(isolated_venv.EMBED_VENV_PATH))
    if not vp.exists():
        return _CheckResult(
            label,
            _FAIL,
            f"absent — run `tube-scout doctor --sync-isolated-venvs` ({vp})",
        )
    python_bin = vp / "bin" / "python"

    probe_src = (
        "import torch;"
        "avail = torch.cuda.is_available();"
        "dc = torch.cuda.device_count();"
        "name = torch.cuda.get_device_name(0) if avail else '';"
        "print(avail, dc, name)"
    )
    try:
        result = subprocess.run(
            [str(python_bin), "-c", probe_src],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return _CheckResult(label, _WARN, "probe timeout", f"venv={vp}")
    except OSError as exc:
        return _CheckResult(label, _FAIL, f"probe failed: {exc}", f"venv={vp}")

    if result.returncode != 0:
        err = result.stderr.strip()
        stderr_tail = err.splitlines()[-1] if err else "?"
        return _CheckResult(
            label,
            _FAIL,
            f"torch import error: {stderr_tail[:200]}",
            result.stderr.strip()[:500],
        )

    stdout = result.stdout.strip()
    parts = stdout.split(maxsplit=2)
    if len(parts) < 2:
        return _CheckResult(label, _WARN, "probe output unparseable", stdout[:200])
    avail_token = parts[0]
    try:
        device_count = int(parts[1])
    except ValueError:
        return _CheckResult(label, _WARN, "probe output unparseable", stdout[:200])
    device_name = parts[2].strip() if len(parts) >= 3 else ""

    if avail_token != "True" or device_count == 0:
        return _CheckResult(
            label,
            _WARN,
            "no CUDA device visible from embed venv (CPU-only fallback)",
        )
    suffix = f", {device_name}" if device_name else ""
    return _CheckResult(
        label,
        _PASS,
        f"{device_count} device{suffix}",
    )


def _check_isolated_venvs() -> list[_CheckResult]:
    """Return the ASR + Embed venv probe rows for the spec 020 report."""
    from tube_scout.services import isolated_venv  # noqa: PLC0415

    return [
        _probe_isolated_venv_version(
            isolated_venv.ASR_VENV_PATH,
            import_target="faster_whisper",
            package_label="faster-whisper",
            extra="asr",
        ),
        _probe_asr_venv_gpu(),
        _probe_isolated_venv_version(
            isolated_venv.EMBED_VENV_PATH,
            import_target="sentence_transformers",
            package_label="sentence-transformers",
            extra="embed",
        ),
        _probe_embed_venv_gpu(),
    ]


def _check_asr_venv_heavy() -> _CheckResult:
    """Heavy-path probe: load a `faster-whisper` model inside the ASR venv.

    Spec 022 FR-001 / SC-002 — the lightweight ``ASR venv`` row only
    proves that ``import faster_whisper`` succeeds, while the actual
    runtime failure mode is the *first model load* (CTranslate2 dlopen
    of CUDA libs / ``WhisperModel.__init__`` invariants). This probe
    runs a one-shot subprocess inside ``~/.cache/tube-scout/venvs/asr``
    that instantiates the smallest production-grade model
    (``tiny`` / ``device='cpu'`` / ``compute_type='int8'``) and prints
    ``OK``.

    Returns:
        ``_CheckResult`` with label ``"ASR venv heavy-path"``. PASS when
        subprocess exits 0 and stdout contains ``OK`` (latency noted in
        detail); FAIL otherwise, with a 1-line root-cause hint plus the
        recovery command ``tube-scout doctor --sync-isolated-venvs``.
        Timeout FAILs additionally surface a HuggingFace cache pre-warm
        one-liner so operators don't waste a venv rebuild on what is
        actually a first-run model download.
    """
    from pathlib import Path  # noqa: PLC0415

    from tube_scout.services import isolated_venv  # noqa: PLC0415

    label = "ASR venv heavy-path"
    vp = Path(str(isolated_venv.ASR_VENV_PATH))
    if not vp.exists():
        return _CheckResult(
            label,
            _FAIL,
            (
                f"absent at {vp} — run "
                "`tube-scout doctor --sync-isolated-venvs`"
            ),
        )
    python_bin = vp / "bin" / "python"

    probe_src = (
        "import faster_whisper;"
        "m = faster_whisper.WhisperModel("
        "'tiny', device='cpu', compute_type='int8');"
        "print('OK')"
    )

    t0 = time.monotonic()
    try:
        result = subprocess.run(
            [str(python_bin), "-c", probe_src],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return _CheckResult(
            label,
            _FAIL,
            (
                "model load timeout (>10s) — likely first-run HuggingFace "
                f"download. Pre-warm: `{python_bin} -c \"from faster_whisper "
                "import WhisperModel; WhisperModel('tiny')\"`, then re-run "
                "`tube-scout doctor`. If timeout persists after cache hit, "
                "run `tube-scout doctor --sync-isolated-venvs`."
            ),
            f"venv={vp}",
        )
    except OSError as exc:
        return _CheckResult(
            label,
            _FAIL,
            (
                f"probe failed: {exc} — run "
                "`tube-scout doctor --sync-isolated-venvs`"
            ),
            f"venv={vp}",
        )

    elapsed = time.monotonic() - t0

    if result.returncode == 0 and "OK" in result.stdout:
        return _CheckResult(
            label,
            _PASS,
            f"tiny model loaded in {elapsed:.1f}s",
        )

    stderr = result.stderr.strip()
    first_line = stderr.splitlines()[0] if stderr else "(no stderr)"
    return _CheckResult(
        label,
        _FAIL,
        (
            f"{first_line[:200]} — check stderr; if venv broken, run "
            "`tube-scout doctor --sync-isolated-venvs`"
        ),
        stderr[:500],
    )


def _check_embed_venv_heavy() -> _CheckResult:
    """Heavy-path probe: load a sentence-transformers model in the embed venv.

    Spec 022 FR-001 / SC-002 — the lightweight ``Embed venv`` row only
    proves that ``import sentence_transformers`` succeeds, while the
    actual runtime failure mode (ZB-1) is the PyTorch C10 ``ApproximateClock``
    dual-read assert that triggers during model instantiation. This
    probe runs a one-shot subprocess inside
    ``~/.cache/tube-scout/venvs/embed`` that instantiates a small model
    (``all-MiniLM-L6-v2``) and prints ``OK``. The probe always injects
    ``KINETO_DISABLE_CPU_BACKEND=1`` into the subprocess environment so
    the probe itself does not re-trigger the C10 path that the spec
    022 FR-001 fix sidesteps (research R-1).

    Returns:
        ``_CheckResult`` with label ``"Embed venv heavy-path"``. PASS
        when subprocess exits 0 and stdout contains ``OK`` (latency
        noted in detail); FAIL otherwise, with a 1-line root-cause hint
        plus the recovery command
        ``tube-scout doctor --sync-isolated-venvs``. Timeout FAILs
        additionally surface a HuggingFace cache pre-warm one-liner
        so operators don't waste a venv rebuild on a first-run
        model download.
    """
    from pathlib import Path  # noqa: PLC0415

    from tube_scout.services import isolated_venv  # noqa: PLC0415

    label = "Embed venv heavy-path"
    vp = Path(str(isolated_venv.EMBED_VENV_PATH))
    if not vp.exists():
        return _CheckResult(
            label,
            _FAIL,
            (
                f"absent at {vp} — run "
                "`tube-scout doctor --sync-isolated-venvs`"
            ),
        )
    python_bin = vp / "bin" / "python"

    probe_src = (
        "from sentence_transformers import SentenceTransformer;"
        "m = SentenceTransformer('all-MiniLM-L6-v2');"
        "print('OK')"
    )

    probe_env = dict(os.environ)
    probe_env["KINETO_DISABLE_CPU_BACKEND"] = "1"

    t0 = time.monotonic()
    try:
        result = subprocess.run(
            [str(python_bin), "-c", probe_src],
            capture_output=True,
            text=True,
            timeout=10,
            env=probe_env,
        )
    except subprocess.TimeoutExpired:
        return _CheckResult(
            label,
            _FAIL,
            (
                "model load timeout (>10s) — likely first-run HuggingFace download. "
                f"Pre-warm: `{python_bin} -c \"from sentence_transformers import "
                "SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')\"`, "
                "then re-run `tube-scout doctor`. If timeout persists after "
                "cache hit, run `tube-scout doctor --sync-isolated-venvs`."
            ),
            f"venv={vp}",
        )
    except OSError as exc:
        return _CheckResult(
            label,
            _FAIL,
            (
                f"probe failed: {exc} — run "
                "`tube-scout doctor --sync-isolated-venvs`"
            ),
            f"venv={vp}",
        )

    elapsed = time.monotonic() - t0

    if result.returncode == 0 and "OK" in result.stdout:
        return _CheckResult(
            label,
            _PASS,
            f"MiniLM model loaded in {elapsed:.1f}s",
        )

    stderr = result.stderr.strip()
    first_line = stderr.splitlines()[0] if stderr else "(no stderr)"
    return _CheckResult(
        label,
        _FAIL,
        (
            f"{first_line[:200]} — check stderr; if venv broken, run "
            "`tube-scout doctor --sync-isolated-venvs`"
        ),
        stderr[:500],
    )


def _check_channel_id_env_hint() -> _CheckResult:
    """Surface the env-var naming hint for ``TUBE_SCOUT_CHANNEL_ID_<ALIAS>``.

    Spec 021 FR-006 / FR-007 — operators occasionally confuse the
    YouTube ``channel ID`` (UC...22 chars) with the department alias.
    The doctor surface advertises the disambiguation in its env-var row
    so that ``tube-scout doctor`` is a single place to discover the
    naming convention. The probe never FAILs — it is informational
    (status WARN when no matching env var is exported, PASS when at
    least one is set).
    """
    from tube_scout.cli._disambiguation import (  # noqa: PLC0415
        CHANNEL_ID_DISAMBIGUATION,
    )

    matches = [k for k in os.environ if k.startswith("TUBE_SCOUT_CHANNEL_ID_")]
    label = f"TUBE_SCOUT_CHANNEL_ID_<ALIAS> ({CHANNEL_ID_DISAMBIGUATION})"
    if matches:
        return _CheckResult(label, _PASS, f"{len(matches)} env var(s) exported")
    return _CheckResult(
        label,
        _WARN,
        "no TUBE_SCOUT_CHANNEL_ID_* env var set — required for OAuth flows",
    )


_MAIN_VENV_LEAK_MODULES: tuple[str, ...] = (
    "torch",
    "faster_whisper",
    "sentence_transformers",
)


def _check_main_venv_leak() -> _CheckResult:
    """Verify the main ``.venv`` cannot import heavy ML deps.

    Spec 020 F-3 + spec 024 FR-034 invariant: the main interpreter
    (``sys.executable``) MUST NOT be able to ``import torch`` /
    ``import faster_whisper`` / ``import sentence_transformers``. A
    successful import on any of the three means an extra leaked into
    the lean venv — operator must rebuild via the recovery command
    surfaced in the FAIL detail (``rm -rf .venv && uv sync``). ASR /
    embed workloads belong in the isolated venvs at
    ``~/.cache/tube-scout/venvs/{asr,embed}`` only.

    See
    ``specs/024-reuse-enrichment-cleanup/contracts/doctor_probe_extension.md``.
    """
    leaked: list[str] = []
    for module_name in _MAIN_VENV_LEAK_MODULES:
        try:
            result = subprocess.run(
                [sys.executable, "-c", f"import {module_name}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return _CheckResult(
                "Main venv leak",
                _FAIL,
                f"probe failed for {module_name}: {exc}",
                f"interpreter={sys.executable}",
            )
        if result.returncode == 0:
            leaked.append(module_name)

    if not leaked:
        names = " / ".join(_MAIN_VENV_LEAK_MODULES)
        return _CheckResult(
            "Main venv leak",
            _PASS,
            f"NONE ({names} all absent in {sys.executable})",
        )
    return _CheckResult(
        "Main venv leak",
        _FAIL,
        (
            f"LEAK detected — {leaked} importable from {sys.executable}. "
            "Run `rm -rf .venv && uv sync` (lean reinstall, no extras). "
            "ASR/embed workloads must live in "
            "~/.cache/tube-scout/venvs/{asr,embed} only."
        ),
    )


def _iter_content_reuse_dbs(data_root: object | None = None) -> list[object]:
    """Enumerate ``data/*/02_analyze/content/content_reuse.db`` paths.

    Spec 023 T064: doctor surface advertises spec 023 v7 migration
    progress across every department present on disk. Returns an empty
    list when ``data/`` is absent (e.g. fresh checkout) so the probes
    short-circuit to ``N/A`` rather than FAIL.

    Args:
        data_root: Override for the data root (Path-like). Defaults to
            ``./data`` relative to ``Path.cwd()``.

    Returns:
        Sorted list of ``Path`` objects to existing ``content_reuse.db``
        files (may be empty).
    """
    from pathlib import Path  # noqa: PLC0415

    root = Path(str(data_root)) if data_root is not None else Path("data")
    if not root.is_dir():
        return []
    return sorted(root.glob("*/02_analyze/content/content_reuse.db"))


def _check_content_reuse_v7_stamp() -> _CheckResult:
    """Verify each ``content_reuse.db`` carries the spec 023 v7 stamp.

    Spec 023 T064: PASS when every discovered database has a row
    ``('spec-023', 'v1')`` in ``_schema_version``. Runs in milliseconds
    (single ``SELECT 1`` per file, no model load, no GPU). Returns N/A
    when no databases are present on disk (fresh checkout / pre-ingest).
    """
    dbs = _iter_content_reuse_dbs()
    label = "SQLite v7 stamp"
    if not dbs:
        return _CheckResult(
            label,
            _WARN,
            (
                "no content_reuse.db found under data/ — "
                "run `tube-scout collect ingest` first"
            ),
        )

    missing: list[str] = []
    errors: list[str] = []
    for db_path in dbs:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                row = conn.execute(
                    "SELECT 1 FROM _schema_version "
                    "WHERE spec='spec-023' AND version='v1'"
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.OperationalError as exc:
            errors.append(f"{db_path.name}: {exc}")
            continue
        if row is None:
            missing.append(str(db_path.parent.parent.parent.name))

    if errors:
        return _CheckResult(
            label,
            _FAIL,
            f"DB error: {errors[0]}",
            "; ".join(errors),
        )
    if missing:
        return _CheckResult(
            label,
            _FAIL,
            (
                f"{len(missing)}/{len(dbs)} department(s) missing v7 stamp "
                f"({', '.join(missing[:3])}) — run `tube-scout reuse analyze`"
            ),
        )
    return _CheckResult(
        label,
        _PASS,
        f"('spec-023', 'v1') stamp present in {len(dbs)} department(s)",
    )


def _check_embeddings_chunked_schema() -> _CheckResult:
    """Verify ``embeddings.parquet`` carries the spec 023 chunked schema.

    Spec 023 T064: PASS when every discovered embedding parquet file has
    a ``chunk_index`` column (chunked + max-pool encoding, R-1). FAIL on
    legacy flat schema (one row per video). Runs in milliseconds via
    ``polars.read_parquet_schema`` (no data read, no GPU).
    """
    from pathlib import Path  # noqa: PLC0415

    label = "Embedding chunked schema"
    data_root = Path("data")
    if not data_root.is_dir():
        return _CheckResult(
            label,
            _WARN,
            "no data/ directory — run `tube-scout collect ingest` first",
        )

    parquets = sorted(data_root.glob("*/02_analyze/reuse/embeddings.parquet"))
    if not parquets:
        return _CheckResult(
            label,
            _WARN,
            "no embeddings.parquet found — run `tube-scout content embed` first",
        )

    try:
        import polars as pl  # noqa: PLC0415
    except ImportError as exc:
        return _CheckResult(
            label,
            _FAIL,
            f"polars import failed: {exc}",
        )

    legacy: list[str] = []
    for pq in parquets:
        try:
            schema = pl.read_parquet_schema(pq)
        except Exception as exc:  # noqa: BLE001 - report whatever polars raises
            return _CheckResult(
                label,
                _FAIL,
                f"Parquet read error on {pq.name}: {exc}",
            )
        if "chunk_index" not in schema:
            legacy.append(str(pq.parent.parent.parent.name))

    if legacy:
        return _CheckResult(
            label,
            _FAIL,
            (
                f"{len(legacy)}/{len(parquets)} department(s) on legacy flat "
                f"schema ({', '.join(legacy[:3])}) — run "
                "`tube-scout content embed --department <alias>`"
            ),
        )
    return _CheckResult(
        label,
        _PASS,
        f"chunk_index column present in {len(parquets)} department(s)",
    )


def _check_backup_plaintext_residue(
    data_root: object | None = None,
) -> _CheckResult:
    """Verify no plaintext migration backups rest under ``data/``.

    Spec 025 FR-016/017 closure gate: every ``.bak`` snapshot produced by
    ``storage/migrate.py`` must be Fernet-encrypted at rest. This probe
    scans ``data/*/02_analyze/content/*.bak`` across all departments and
    classifies each via
    :func:`tube_scout.storage.backup_crypto.is_encrypted`.

    Args:
        data_root: Override for the data root (Path-like). Defaults to
            ``./data`` relative to ``Path.cwd()``.

    Returns:
        ``_CheckResult`` labelled ``"Backup plaintext residue"``. PASS
        when no ``.bak`` files exist or all are encrypted; FAIL when any
        is plaintext, with the count and offending path(s) in the detail.
    """
    from pathlib import Path  # noqa: PLC0415

    from tube_scout.storage.backup_crypto import is_encrypted  # noqa: PLC0415

    label = "Backup plaintext residue"
    root = Path(str(data_root)) if data_root is not None else Path("data")
    if not root.is_dir():
        return _CheckResult(label, _PASS, "no data/ directory — nothing to scan")

    baks = sorted(root.glob("*/02_analyze/content/*.bak"))
    if not baks:
        return _CheckResult(label, _PASS, "no .bak files under data/")

    plaintext = [bak for bak in baks if not is_encrypted(bak)]
    if plaintext:
        shown = ", ".join(str(p) for p in plaintext[:3])
        return _CheckResult(
            label,
            _FAIL,
            (
                f"{len(plaintext)}/{len(baks)} backup(s) plaintext ({shown}) — "
                "re-run migration or "
                "`backup_crypto.encrypt_existing_plaintext_backups`"
            ),
        )
    return _CheckResult(
        label,
        _PASS,
        f"all {len(baks)} backup(s) encrypted",
    )


def _check_migration_backup_accumulation() -> _CheckResult:
    """Warn when superseded migration backups (``.v*.bak``) accumulate.

    Privacy audit H-1 (2026-06-13, ``docs/data-retention-policy.md`` §5):
    each backup is a full PII/evaluation-data copy that rectification
    never reaches. The migration runners now prune to the newest backup;
    this probe catches copies left behind by older releases or pruning
    failures. Runs in milliseconds (glob only, no DB open).
    """
    label = "Migration backup retention"
    dbs = _iter_content_reuse_dbs()
    if not dbs:
        return _CheckResult(label, _PASS, "no content_reuse.db found under data/")

    excess: list[str] = []
    total = 0
    for db_path in dbs:
        baks = sorted(db_path.parent.glob(db_path.name + ".v*.bak"))
        total += len(baks)
        if len(baks) > 1:
            excess.append(f"{db_path.parent.parent.parent.name}: {len(baks)}")
    if excess:
        return _CheckResult(
            label,
            _WARN,
            (
                f"{len(excess)} department(s) hold >1 migration backup "
                f"({'; '.join(excess[:3])}) — each is a full PII copy; "
                "keep only the newest (data-retention-policy.md §5)"
            ),
        )
    return _CheckResult(
        label, _PASS, f"{total} backup(s) total, ≤1 per database"
    )


def _run_checks(*, verbose: bool) -> list[_CheckResult]:
    return [
        _check_python(),
        _check_nix_shell(),
        _check_ld_library_path(),
        _check_which("fpcalc"),
        _check_which("ffmpeg"),
        _check_which("sqlite3"),
        _check_nvidia_smi(verbose=verbose),
        _check_sqlite_version(),
        *_check_isolated_venvs(),
        _check_asr_venv_heavy(),
        _check_embed_venv_heavy(),
        _check_main_venv_leak(),
        _check_channel_id_env_hint(),
        _check_content_reuse_v7_stamp(),
        _check_embeddings_chunked_schema(),
        _check_backup_plaintext_residue(),
        _check_migration_backup_accumulation(),
    ]


def doctor_command(
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show raw output for each check."
    ),
    exit_code: bool = typer.Option(
        False,
        "--exit-code",
        help="Exit 1 if any check is FAIL (default: always exit 0).",
    ),
    sync_isolated_venvs: bool = typer.Option(
        False,
        "--sync-isolated-venvs",
        help=(
            "Force-resync the ASR + embed isolated venvs "
            "(~/.cache/tube-scout/venvs/) before running the checks. "
            "Use after a [asr]/[embed] extra change in pyproject.toml."
        ),
    ),
) -> None:
    """Print environment diagnostics for tube-scout runtime dependencies.

    Checks Python interpreter, Nix devShell, faster-whisper, LD_LIBRARY_PATH CUDA,
    external binaries (fpcalc/ffmpeg/sqlite3/nvidia-smi), torch CUDA, sqlite3 version,
    ASR/embed isolated venvs, and the main venv torch leak (spec 020 F-3).
    """
    if sync_isolated_venvs:
        from tube_scout.services import isolated_venv  # noqa: PLC0415

        isolated_venv.ensure_asr_venv(force_resync=True)
        isolated_venv.ensure_embed_venv(force_resync=True)

    results = _run_checks(verbose=verbose)

    table = Table(title="tube-scout doctor", show_header=True, header_style="bold")
    table.add_column("항목", style="cyan", min_width=28)
    table.add_column("상태", min_width=8)
    table.add_column("세부 정보")
    if verbose:
        table.add_column("raw")

    any_fail = False
    for r in results:
        if "FAIL" in r.status:
            any_fail = True
        if verbose:
            table.add_row(r.label, r.status, r.detail, r.verbose_detail)
        else:
            table.add_row(r.label, r.status, r.detail)

    _console.print(table)

    if exit_code and any_fail:
        raise SystemExit(1)
