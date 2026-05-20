"""Help-message CLI command extractor (spec 020 T009 / FR-005).

Implements research.md R-4 + contracts/help_message_invoke.contract.md:
scan four source families for backtick-quoted ``tube-scout <cmd ...>``
tokens and return the deduplicated set so the contract test can invoke
``--help`` against each candidate. Dead pointers (e.g., a docstring
that still references a removed CLI verb) surface as Typer exit-code-2
failures.

Source families:

1. ``src/tube_scout/**/*.py`` — module / class / function docstrings and
   every ``ast.Constant`` (str) literal walked via :func:`ast.walk`.
2. ``pyproject.toml`` — extras descriptions and inline comments.
3. ``README.md`` — backtick code spans.
4. ``quickstart.md`` (operator-facing). The repo currently houses this
   file under ``docs/quickstart.md``; both locations are tried.

The PATTERN regex is intentionally narrow — backtick + literal
``tube-scout`` + 1-4 lowercase / dash tokens — so prose like
"tube-scout supports it" (no backticks) is excluded.
"""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

PATTERN: re.Pattern[str] = re.compile(
    r"`tube-scout\s+([a-z\-]+(?:\s+[a-z\-]+){0,3})\b"
)

SOURCE_GLOB_PYTHON: str = "src/tube_scout/**/*.py"
SOURCE_FILES_OTHER: tuple[str, ...] = (
    "pyproject.toml",
    "README.md",
    "quickstart.md",
    "docs/quickstart.md",
)


def _commands_from_text_blob(text: str) -> set[tuple[str, ...]]:
    """Apply PATTERN to a free-form text blob and tuple-ify each match."""
    return {
        tuple(match.group(1).split())
        for match in PATTERN.finditer(text)
    }


def extract_commands_from_python(path: Path) -> set[tuple[str, ...]]:
    """Extract `tube-scout <cmd ...>` tokens from a Python source file.

    Walks the file's AST. For every ``ast.Constant`` whose value is a
    ``str`` the PATTERN regex is applied; this naturally covers module,
    class, and function docstrings (each lives as the first
    ``ast.Constant`` of its body) plus any other string literal.

    On :class:`SyntaxError` the file is treated as empty (a logged
    warning is emitted) — one un-parseable file must not crash the
    cross-spec contract scan.

    Args:
        path: Absolute path to a Python source file.

    Returns:
        Set of command-token tuples, e.g.
        ``{("content", "embed"), ("reuse", "analyze")}``.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("help_message_registry: cannot read %s: %s", path, exc)
        return set()

    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        logger.warning("help_message_registry: cannot parse %s: %s", path, exc)
        return set()

    commands: set[tuple[str, ...]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            commands |= _commands_from_text_blob(node.value)
    return commands


def extract_commands_from_text(path: Path) -> set[tuple[str, ...]]:
    """Extract `tube-scout <cmd ...>` tokens from a non-Python text file.

    Reads the whole file as UTF-8 and applies the PATTERN regex.
    A missing file returns the empty set (caller treats this as "no
    contribution") rather than raising — the four source families are
    optional individually; their union is what matters.
    """
    if not path.exists():
        return set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("help_message_registry: cannot read %s: %s", path, exc)
        return set()
    return _commands_from_text_blob(text)


def extract_all(repo_root: Path) -> set[tuple[str, ...]]:
    """Scan all four source families under ``repo_root`` and union.

    Args:
        repo_root: Repository root that contains ``src/``,
            ``pyproject.toml``, ``README.md``, and (optionally)
            ``quickstart.md`` or ``docs/quickstart.md``.

    Returns:
        Deduplicated set of command-token tuples across all sources.
    """
    commands: set[tuple[str, ...]] = set()

    python_root = repo_root / "src" / "tube_scout"
    if python_root.exists():
        for py_path in python_root.rglob("*.py"):
            commands |= extract_commands_from_python(py_path)

    for relpath in SOURCE_FILES_OTHER:
        commands |= extract_commands_from_text(repo_root / relpath)

    return commands
