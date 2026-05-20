"""T009 RED — help_message_registry extractor unit tests.

Covers research.md R-4 + contracts/help_message_invoke.contract.md:
PATTERN regex, ast.walk + ast.get_docstring on Python files, raw-text
regex on the 3 non-Python source families. Uses tmp_path fixtures — no
real-repo file IO.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def test_extract_from_python_docstring_single_command(tmp_path: Path) -> None:
    """Module docstring containing `tube-scout content embed` → captured."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "mod.py"
    src.write_text(
        '"""Some helper.\n\nRun `tube-scout content embed` first.\n"""\n',
        encoding="utf-8",
    )

    commands = extract_commands_from_python(src)

    assert ("content", "embed") in commands


def test_extract_from_python_multiple_commands(tmp_path: Path) -> None:
    """Multiple distinct tokens in a single file → all captured."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "mod.py"
    src.write_text(
        '"""Run `tube-scout reuse analyze` after `tube-scout content embed`."""\n'
        "MSG = 'See `tube-scout reuse status` for progress.'\n",
        encoding="utf-8",
    )

    commands = extract_commands_from_python(src)

    assert ("reuse", "analyze") in commands
    assert ("content", "embed") in commands
    assert ("reuse", "status") in commands


def test_extract_from_python_in_string_literal(tmp_path: Path) -> None:
    """Plain string literal (not docstring) is also walked by ast.walk."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "mod.py"
    src.write_text(
        "def f():\n"
        "    return 'Try `tube-scout doctor` to diagnose.'\n",
        encoding="utf-8",
    )

    commands = extract_commands_from_python(src)

    assert ("doctor",) in commands


def test_extract_from_python_empty_when_no_pattern(tmp_path: Path) -> None:
    """Python file with no backtick-tube-scout token → empty set."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "mod.py"
    src.write_text(
        '"""Plain docstring with no commands."""\nX = 1\n',
        encoding="utf-8",
    )

    commands = extract_commands_from_python(src)

    assert commands == set()


def test_extract_from_python_syntax_error_returns_empty(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Unparseable Python source → empty set + logged warning (no crash)."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "broken.py"
    src.write_text("def f(:\n    pass\n", encoding="utf-8")

    commands = extract_commands_from_python(src)

    assert commands == set()


def test_extract_from_python_multiline_docstring(tmp_path: Path) -> None:
    """Multi-line docstring with the command inside still extracts."""
    from tube_scout.services.help_message_registry import extract_commands_from_python

    src = tmp_path / "mod.py"
    src.write_text(
        '"""First line.\n'
        "\n"
        "Second paragraph mentioning `tube-scout collect ingest` here.\n"
        "Third line.\n"
        '"""\n',
        encoding="utf-8",
    )

    commands = extract_commands_from_python(src)

    assert ("collect", "ingest") in commands


def test_extract_from_text_quickstart_md(tmp_path: Path) -> None:
    """Raw text file (e.g., quickstart.md) → regex match."""
    from tube_scout.services.help_message_registry import extract_commands_from_text

    src = tmp_path / "quickstart.md"
    src.write_text(
        "# Quickstart\n\n"
        "Run `tube-scout reuse analyze` to start the analysis.\n",
        encoding="utf-8",
    )

    commands = extract_commands_from_text(src)

    assert ("reuse", "analyze") in commands


def test_extract_from_text_missing_file_returns_empty(tmp_path: Path) -> None:
    """Absent file → empty set (not a crash)."""
    from tube_scout.services.help_message_registry import extract_commands_from_text

    commands = extract_commands_from_text(tmp_path / "nope.md")

    assert commands == set()


def test_extract_all_unions_four_source_families(tmp_path: Path) -> None:
    """extract_all walks all 4 source families and returns the union."""
    from tube_scout.services.help_message_registry import extract_all

    # Family 1: src/tube_scout/**/*.py
    src_dir = tmp_path / "src" / "tube_scout" / "services"
    src_dir.mkdir(parents=True)
    (src_dir / "fingerprint.py").write_text(
        '"""Run `tube-scout content embed` to bootstrap."""\n',
        encoding="utf-8",
    )

    # Family 2: pyproject.toml
    (tmp_path / "pyproject.toml").write_text(
        "# Operators run `tube-scout doctor` to diagnose.\n",
        encoding="utf-8",
    )

    # Family 3: README.md
    (tmp_path / "README.md").write_text(
        "See `tube-scout reuse analyze` for details.\n",
        encoding="utf-8",
    )

    # Family 4: quickstart.md (located at docs/quickstart.md per repo
    # convention; helper should accept either location).
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "quickstart.md").write_text(
        "Run `tube-scout reuse status` to inspect.\n",
        encoding="utf-8",
    )

    commands = extract_all(tmp_path)

    assert ("content", "embed") in commands
    assert ("doctor",) in commands
    assert ("reuse", "analyze") in commands
    assert ("reuse", "status") in commands


def test_extract_all_handles_missing_sources(tmp_path: Path) -> None:
    """Missing pyproject.toml / README / quickstart → still returns Python results."""
    from tube_scout.services.help_message_registry import extract_all

    src_dir = tmp_path / "src" / "tube_scout"
    src_dir.mkdir(parents=True)
    (src_dir / "x.py").write_text(
        '"""Try `tube-scout doctor`."""\n', encoding="utf-8"
    )

    commands = extract_all(tmp_path)

    assert ("doctor",) in commands


def test_pattern_token_length_capped_at_four(tmp_path: Path) -> None:
    """Pattern captures at most 4 tokens after `tube-scout`."""
    from tube_scout.services.help_message_registry import PATTERN

    text = "Run `tube-scout a b c d e` for fun."
    match = PATTERN.search(text)

    assert match is not None
    # Match should stop at 4 tokens.
    tokens = match.group(1).split()
    assert len(tokens) <= 4
