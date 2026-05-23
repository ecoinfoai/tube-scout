"""Isolated venv helper for ASR / embed subprocess wrappers (spec 020 T008).

Implements research.md R-1 (uv 별도 가상환경 두 개 운영) and R-2
(subprocess boundary protocol). The main `.venv` keeps only the lean
default surface; ASR (`[asr]` extra) and caption embeddings (`[embed]`
extra) each live in a dedicated venv under
``~/.cache/tube-scout/venvs/{asr,embed}/`` so heavy ML imports never
leak into the main process.

The main process invokes wrappers via :func:`invoke_wrapper`, which runs
``uv run --project <repo-root> --python <venv>/bin/python -m <module>``
and parses the wrapper's final stdout line as JSON. Exit codes follow
the Rust-worker convention (0 = success, 1 = user fault, 2 = system
fault) so retry policy stays consistent across language boundaries.

Constitution II (Fail-Fast): every non-zero exit raises a typed
exception with the wrapper's English stderr forwarded — no silent
fallbacks, no exit-code-to-string interpolation that hides the
underlying message.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

ASR_VENV_PATH: Path = Path("~/.cache/tube-scout/venvs/asr").expanduser()
EMBED_VENV_PATH: Path = Path("~/.cache/tube-scout/venvs/embed").expanduser()

DEFAULT_ASR_TIMEOUT_SECONDS: float = 600.0
DEFAULT_EMBED_TIMEOUT_SECONDS: float = 60.0

# Repo root resolved from this file's location:
# services/isolated_venv.py → services/ → tube_scout/ → src/ → <repo-root>/.
# The wrapper subprocesses still need this path so `uv run --project`
# can locate the main lockfile; callers may override per-call via
# :func:`invoke_wrapper` if a custom layout is needed.
_REPO_ROOT: Path = Path(__file__).resolve().parents[3]


def _run_uv_sync(venv_path: Path, extra: str) -> None:
    """Run `uv sync --extra <extra> --no-default-groups` for the venv.

    Raises:
        RuntimeError: uv exits non-zero. Stderr is captured into the
            message for operator diagnosis.
    """
    venv_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "uv",
        "sync",
        "--project",
        str(_REPO_ROOT),
        "--extra",
        extra,
        "--no-default-groups",
        "--python-preference",
        "only-managed",
    ]
    # Extend rather than replace os.environ: passing env={...} as a bare
    # dict would drop PATH (uv binary unlocatable), HOME (uv cache
    # resolution), and LD_LIBRARY_PATH (Consistency Invariant §1 — GPU
    # CUDA dlopen surface).
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv_path)},
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"uv sync --extra {extra} failed (exit {result.returncode}): "
            f"{result.stderr.strip()[:500]}"
        )


def ensure_asr_venv(*, force_resync: bool = False) -> Path:
    """Ensure the ASR isolated venv exists at :data:`ASR_VENV_PATH`.

    Idempotent — no-op when the directory exists and ``force_resync``
    is False.

    Args:
        force_resync: Force a fresh ``uv sync`` even when the venv
            already exists. Use after a `pyproject.toml` change that
            touches the `[asr]` extra.

    Returns:
        Absolute path to the venv directory.

    Raises:
        RuntimeError: uv invocation failed; stderr forwarded.
    """
    if ASR_VENV_PATH.exists() and not force_resync:
        return ASR_VENV_PATH
    _run_uv_sync(ASR_VENV_PATH, "asr")
    return ASR_VENV_PATH


def ensure_embed_venv(*, force_resync: bool = False) -> Path:
    """Ensure the caption-embedding isolated venv exists.

    Mirror of :func:`ensure_asr_venv` for the ``[embed]`` extra.
    """
    if EMBED_VENV_PATH.exists() and not force_resync:
        return EMBED_VENV_PATH
    _run_uv_sync(EMBED_VENV_PATH, "embed")
    return EMBED_VENV_PATH


def invoke_wrapper(
    *,
    venv_path: Path,
    module: str,
    stdin_json: str,
    timeout: float,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Invoke a wrapper module in an isolated venv.

    Calls ``uv run --project <repo-root> --python <venv>/bin/python -m
    <module>``, piping ``stdin_json`` to the wrapper's stdin. Parses the
    last stdout line as JSON and returns the resulting dict. Earlier
    stdout lines (progress events) are discarded; wrappers should emit
    progress on stderr per R-2.

    Args:
        venv_path: Isolated venv directory (typically
            :data:`ASR_VENV_PATH` or :data:`EMBED_VENV_PATH`).
        module: Fully-qualified Python module name run with ``-m``.
        stdin_json: JSON string sent as the wrapper's stdin.
        timeout: Hard timeout in seconds.
        env: Optional environment mapping forwarded verbatim to the
            wrapper subprocess. When ``None`` the wrapper inherits the
            current process environment via ``os.environ``. Spec 022
            FR-001 uses this hook to inject
            ``KINETO_DISABLE_CPU_BACKEND=1`` ahead of the embed wrapper.

    Returns:
        Parsed JSON dict from the wrapper's final stdout line.

    Raises:
        ValueError: Wrapper exited with code 1 (user fault); stderr
            forwarded.
        RuntimeError: Wrapper exited with code 2 (system fault) or any
            other non-zero code; stderr and exit code forwarded.
        TimeoutError: Wrapper did not return within ``timeout``
            seconds.
    """
    python_bin = venv_path / "bin" / "python"
    cmd = [
        "uv",
        "run",
        "--project",
        str(_REPO_ROOT),
        "--python",
        str(python_bin),
        "-m",
        module,
    ]
    try:
        result = subprocess.run(
            cmd,
            input=stdin_json,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(
            f"wrapper {module} did not complete within {timeout}s"
        ) from exc

    if result.returncode == 0:
        last_line = _last_nonempty_line(result.stdout)
        if last_line is None:
            raise RuntimeError(
                f"wrapper {module} exited 0 but produced no stdout JSON line"
            )
        try:
            parsed = json.loads(last_line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"wrapper {module} stdout last line was not JSON: {last_line!r}"
            ) from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(
                f"wrapper {module} returned non-object JSON: {type(parsed).__name__}"
            )
        return parsed

    stderr = result.stderr.strip()
    if result.returncode == 1:
        raise ValueError(f"wrapper {module} user fault: {stderr}")
    if result.returncode == 2:
        raise RuntimeError(f"wrapper {module} system fault: {stderr}")
    raise RuntimeError(
        f"wrapper {module} exited {result.returncode}: {stderr}"
    )


def _last_nonempty_line(text: str) -> str | None:
    """Return the last non-empty line of ``text``, or None if absent."""
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return None
