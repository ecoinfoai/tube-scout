r"""Spec 020 T026 — Help message CLI invoke contract test (FR-005, US3).

Implements ``contracts/help_message_invoke.contract.md``: walk the four
source families via :func:`help_message_registry.extract_all`, then for
every backtick-quoted ``tube-scout <cmd ...>`` token invoke
``<tokens> --help`` against the root Typer app. Any extracted command
that fails to resolve (exit code != 0) is a *dead pointer* and the test
fails with the offending tuple in the assertion message.

Three test classes:

1. :class:`TestExtractAllBaseline` — known-good commands must appear in
   the extracted set (positive baseline; guards the extractor against
   silent regression).
2. :class:`TestNoDeadPointersInRealRepo` — every command surfaced by
   ``extract_all`` on the real repo root must respond to ``--help``
   with exit code 0 (regression-prevention contract).
3. :class:`TestSyntheticDeadPointerDetection` — a synthetic source file
   containing a deliberately invalid ``tube-scout absolutely-nonexistent``
   reference must be caught by the same extractor + invoker pipeline
   (negative test; guards the test itself against silent passes).

Design decisions:

- The contract regex (``r"`tube-scout\s+([a-z\-]+(?:\s+[a-z\-]+){0,3})\b"``)
  greedily captures up to four lowercase / dash tokens after
  ``tube-scout``. In practice many real messages include a trailing
  flag (e.g. ```tube-scout collect ingest --department <alias>```), so
  the extractor returns tuples like ``("collect", "ingest", "--department")``.
  This module *normalises* each tuple by truncating at the first token
  that starts with ``-`` — flags are not subcommands and must not be
  passed positionally to ``CliRunner``. The empty tuple (rare: a bare
  ``tube-scout --foo``) is discarded.
- Invocation uses ``typer.testing.CliRunner`` against
  ``tube_scout.cli.main.app`` so the test never spawns a subprocess and
  is fully hermetic.
- ImportError detection: research.md R-4 mentions that a command whose
  ``--help`` triggers an optional-extra ImportError should still PASS
  iff the surrounding source includes a ``--extra <name>`` hint. The
  current repo lazy-imports every optional dep behind the command body,
  so ``--help`` exits 0 even when ``[embed]``/``[asr]``/etc. are absent
  — the ImportError branch is therefore not exercised here. Should a
  future change regress that property the resulting non-zero exit code
  will surface as a dead pointer and the test will fail.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT: Path = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def repo_root() -> Path:
    """Repository root (the directory containing ``pyproject.toml``)."""
    assert (REPO_ROOT / "pyproject.toml").exists(), (
        f"REPO_ROOT={REPO_ROOT} does not look like a tube-scout checkout"
    )
    return REPO_ROOT


def _strip_trailing_flags(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Truncate a token tuple at the first flag-style entry.

    The extractor regex permits ``-`` inside tokens (so ``add-department``
    survives) which also matches ``--channel`` etc. Flags are not
    positional subcommands and must be dropped before invoking
    ``--help`` against the Typer app.
    """
    out: list[str] = []
    for token in tokens:
        if token.startswith("-"):
            break
        out.append(token)
    return tuple(out)


class TestExtractAllBaseline:
    """Positive baseline — known commands must be in the extracted set."""

    def test_extract_all_includes_known_commands(self, repo_root: Path) -> None:
        """``content embed`` + ``collect ingest`` must surface from real sources.

        These two are deliberately referenced from multiple spec 020
        baselines (commit ``8c267fa`` for ``content embed``, F-4 fix in
        ``cli/reuse.py:108-118`` for ``collect ingest``). Their absence
        would mean the extractor walks the wrong files or the regex
        regressed.
        """
        from tube_scout.services.help_message_registry import extract_all

        commands = extract_all(repo_root)

        assert ("content", "embed") in commands, (
            f"`tube-scout content embed` was expected in extracted set; "
            f"got {len(commands)} commands: {sorted(commands)}"
        )
        assert ("collect", "ingest") in commands or any(
            c[:2] == ("collect", "ingest") for c in commands
        ), (
            f"`tube-scout collect ingest` was expected in extracted set; "
            f"got {len(commands)} commands: {sorted(commands)}"
        )


class TestNoDeadPointersInRealRepo:
    """Every extracted command must respond to ``--help`` with exit 0."""

    def test_all_extracted_commands_resolve(self, repo_root: Path) -> None:
        """No dead pointers across the real repository.

        Walks ``src/tube_scout/**/*.py``, ``pyproject.toml``,
        ``README.md``, and ``(docs/)?quickstart.md``; for each unique
        ``(tokens, ...)`` invokes ``<tokens> --help`` via Typer's
        ``CliRunner``. The empty tuple is skipped. The assertion lists
        every dead pointer so a single run identifies all violations.
        """
        from typer.testing import CliRunner

        from tube_scout.cli.main import app
        from tube_scout.services.help_message_registry import extract_all

        runner = CliRunner()
        commands = extract_all(repo_root)

        candidates: set[tuple[str, ...]] = set()
        for raw in commands:
            normalised = _strip_trailing_flags(raw)
            if normalised:
                candidates.add(normalised)

        dead: list[tuple[tuple[str, ...], int, str]] = []
        for cmd in sorted(candidates):
            result = runner.invoke(app, [*cmd, "--help"])
            if result.exit_code != 0:
                dead.append((cmd, result.exit_code, (result.stdout or "")[:120]))

        assert not dead, (
            "Dead pointer(s) in operator-visible help messages — every "
            "backtick `tube-scout <cmd ...>` token must resolve to a "
            f"registered Typer command:\n{dead}"
        )


class TestSyntheticDeadPointerDetection:
    """Negative test — the pipeline must detect a planted dead pointer."""

    def test_synthetic_dead_pointer_caught(self, tmp_path: Path) -> None:
        """A tmp_path module referencing a nonexistent command fails the gate.

        Plants a single Python file whose docstring references
        ``tube-scout absolutely-nonexistent-command`` and confirms that
        (a) the extractor surfaces the bad token and (b) invoking it via
        ``CliRunner`` yields a non-zero exit code. Together these prove
        the regression-prevention pipeline actually works — without this
        negative the positive test could silently pass on an empty set.
        """
        from typer.testing import CliRunner

        from tube_scout.cli.main import app
        from tube_scout.services.help_message_registry import (
            extract_commands_from_python,
        )

        src = tmp_path / "synthetic.py"
        src.write_text(
            '"""Run `tube-scout absolutely-nonexistent-command` to break things."""\n',
            encoding="utf-8",
        )

        commands = extract_commands_from_python(src)
        normalised = {
            _strip_trailing_flags(c) for c in commands
        }
        normalised.discard(())

        assert ("absolutely-nonexistent-command",) in normalised, (
            f"Extractor should surface the planted bad token; got {normalised}"
        )

        runner = CliRunner()
        result = runner.invoke(app, ["absolutely-nonexistent-command", "--help"])
        assert result.exit_code != 0, (
            "CliRunner should reject the planted bad token but reported "
            f"exit_code={result.exit_code}; stdout={result.stdout[:200]}"
        )
