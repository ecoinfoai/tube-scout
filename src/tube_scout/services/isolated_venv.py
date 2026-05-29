"""Isolated venv helper for ASR / embed subprocess wrappers (spec 020 T008).

Implements research.md R-1 (uv 별도 가상환경 두 개 운영) and R-2
(subprocess boundary protocol). The main `.venv` keeps only the lean
default surface; ASR (`[asr]` extra) and caption embeddings (`[embed]`
extra) each live in a dedicated venv under
``~/.cache/tube-scout/venvs/{asr,embed}/`` so heavy ML imports never
leak into the main process.

The main process invokes wrappers via :func:`invoke_wrapper`, which runs
the isolated venv's interpreter directly (``<venv>/bin/python -m
<module>``) and parses the wrapper's final stdout line as JSON. (Spec 022
F11: it deliberately does NOT wrap with ``uv run --project`` — that
re-resolves sys.path back to the lean main ``.venv`` and breaks the heavy
ML imports.) Exit codes follow the Rust-worker convention (0 = success,
1 = user fault, 2 = system fault) so retry policy stays consistent across
language boundaries.

Constitution II (Fail-Fast): every non-zero exit raises a typed
exception with the wrapper's English stderr forwarded — no silent
fallbacks, no exit-code-to-string interpolation that hides the
underlying message.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
from collections.abc import Iterator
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


@contextlib.contextmanager
def _venv_lock(name: str) -> Iterator[None]:
    """Acquire an exclusive lock on ``~/.cache/tube-scout/venvs/.lock-{name}``.

    Spec 022 FR-004. Two parallel ``ensure_*_venv`` callers must not
    race on the same swap target. The lock is held for the duration of
    the install + rename window; the file itself stays on disk between
    runs because removing it would race with a concurrent acquirer.

    Args:
        name: Logical venv name — ``"asr"`` or ``"embed"``. Used as the
            lock filename suffix so the two venvs do not block each
            other.

    Yields:
        ``None``. Use as a ``with`` statement around the install +
        atomic swap window.
    """
    cache_root = ASR_VENV_PATH.parent
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / f".lock-{name}"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_resync(venv_path: Path, extra: str) -> None:
    """Run ``uv sync`` into a tmp dir and atomically swap it into place.

    Spec 022 FR-004 / T016. The previous venv is preserved at
    ``<venv_path>.prev`` so an operator can roll back manually after a
    failed sentence-transformers / faster-whisper upgrade; the in-flight
    install lives at ``<venv_path>.new`` and is removed on any failure
    so the canonical ``<venv_path>`` survives untouched.

    Args:
        venv_path: Target venv path (e.g. :data:`EMBED_VENV_PATH`).
        extra: Optional-dependency extra name passed to ``uv sync``.

    Raises:
        RuntimeError: ``uv sync`` failed; the original venv at
            ``<venv_path>`` is untouched and ``<venv_path>.new`` is
            cleaned up before re-raising.
    """
    new_path = venv_path.with_suffix(venv_path.suffix + ".new")
    prev_path = venv_path.with_suffix(".prev")
    # Clear any leftover from a prior failed attempt.
    if new_path.exists():
        shutil.rmtree(new_path)

    try:
        _run_uv_sync(new_path, extra)
    except Exception:
        # The new install never reached a usable state; drop the partial
        # tree and let the caller see the original ``<venv_path>`` as
        # the authoritative venv (rollback contract).
        if new_path.exists():
            shutil.rmtree(new_path)
        raise

    # Swap window — both renames are file-system metadata ops on POSIX
    # so the only failure mode is missing parent / cross-device. The
    # parent is the same cache dir for both names, so this is safe.
    if prev_path.exists():
        shutil.rmtree(prev_path)
    if venv_path.exists():
        os.rename(venv_path, prev_path)
    os.rename(new_path, venv_path)


def _reject_non_directory(path: Path) -> None:
    """Raise when ``path`` exists but is not a directory (spec 024 FR-035).

    ``Path.exists()`` returns True for any filesystem entry, including a
    regular file or a broken symlink — both make the wrapper subprocess
    fail opaquely later on ``<venv>/bin/python``. Fail fast at the
    helper boundary with an English error that names the bad path so
    the operator can move/delete it before the next attempt.
    """
    if path.exists() and not path.is_dir():
        raise RuntimeError(
            f"isolated venv path {path} exists but is not a directory; "
            "move or delete the file and re-run "
            "`tube-scout doctor --sync-isolated-venvs`."
        )


def ensure_asr_venv(*, force_resync: bool = False) -> Path:
    """Ensure the ASR isolated venv exists at :data:`ASR_VENV_PATH`.

    Idempotent — no-op when the directory exists and ``force_resync``
    is False. When ``force_resync`` is True the swap is atomic: a fresh
    venv is built at ``<path>.new``, the existing ``<path>`` is moved to
    ``<path>.prev`` so the operator can roll back manually, and the
    fresh venv takes its place (spec 022 FR-004).

    Args:
        force_resync: Force a fresh ``uv sync`` even when the venv
            already exists. Use after a `pyproject.toml` change that
            touches the `[asr]` extra.

    Returns:
        Absolute path to the venv directory.

    Raises:
        RuntimeError: uv invocation failed (stderr forwarded; the
            original ``<path>`` survives untouched) OR the path exists
            as a regular file (spec 024 FR-035 boundary check).
    """
    _reject_non_directory(ASR_VENV_PATH)
    if ASR_VENV_PATH.is_dir() and not force_resync:
        return ASR_VENV_PATH
    with _venv_lock("asr"):
        if ASR_VENV_PATH.is_dir() and force_resync:
            _atomic_resync(ASR_VENV_PATH, "asr")
        else:
            _run_uv_sync(ASR_VENV_PATH, "asr")
    return ASR_VENV_PATH


def ensure_embed_venv(*, force_resync: bool = False) -> Path:
    """Ensure the caption-embedding isolated venv exists.

    Mirror of :func:`ensure_asr_venv` for the ``[embed]`` extra; the
    atomic-swap + ``<path>.prev`` rollback contract is identical, and
    the spec 024 FR-035 ``is_dir()`` boundary check is enforced here as
    well.
    """
    _reject_non_directory(EMBED_VENV_PATH)
    if EMBED_VENV_PATH.is_dir() and not force_resync:
        return EMBED_VENV_PATH
    with _venv_lock("embed"):
        if EMBED_VENV_PATH.is_dir() and force_resync:
            _atomic_resync(EMBED_VENV_PATH, "embed")
        else:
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

    Calls the isolated venv's interpreter directly
    (``<venv>/bin/python -m <module>``), piping ``stdin_json`` to the
    wrapper's stdin. Parses the last stdout line as JSON and returns the
    resulting dict. (Spec 022 F11: it does NOT use ``uv run --project``,
    which would re-resolve sys.path to the lean main ``.venv``.) Earlier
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
    # Spec 022 F11: invoke the isolated venv's python directly. Wrapping
    # with ``uv run --project <main_repo>`` makes uv re-resolve the
    # environment from the main pyproject.toml/uv.lock, which silently
    # switches sys.path back to the lean main ``.venv`` (no
    # sentence-transformers, no faster-whisper per invariant §5). The
    # wrapper module then raises ImportError at the first heavy import
    # and the operator sees the misleading
    # ``sentence-transformers is required`` user fault. Calling the
    # isolated python directly preserves its own sys.path and matches the
    # doctor heavy-path probe pattern (``cli/doctor.py:629``) that is
    # already known to load the model successfully.
    python_bin = venv_path / "bin" / "python"
    cmd = [str(python_bin), "-m", module]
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
