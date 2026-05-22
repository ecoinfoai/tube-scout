"""T011 RED — integration tests for ``collect ingest`` US1 scenarios (spec 021).

End-to-end coverage of User Story 1 acceptance scenarios 1-4
(specs/021-cli-vocabulary-consistency/spec.md), exercised against the
production ``tube-scout`` console script via ``subprocess.run``:

1. **Deprecation warning fires** — invoking with ``--channel <alias>``
   emits the exact byte-identical stderr line specified by
   contracts/cli-options.md §3.
2. **New canonical surface is silent** — invoking with
   ``--department <alias>`` emits zero deprecation warning.
3. **Suppress via env var** — setting
   ``TUBE_SCOUT_NO_DEPRECATION_WARN=1`` suppresses the warning even
   when ``--channel`` is used (contracts/cli-options.md §4).
4. **Option conflict** — passing both ``--channel`` and
   ``--department`` produces exit code 2 with both option names in
   stderr (contracts/cli-options.md §5).

Fixture strategy: ``--takeout-dir`` points at a nonexistent path so the
ingest pipeline fails fast *after* the alias-resolution step. This
keeps the test focused on the option-parsing layer (warning emission,
suppress, conflict) and decouples it from the full Takeout pipeline.
The exit code is therefore not asserted on scenarios 1-3 — only the
*warning text* presence/absence in stderr is — because the post-T012
implementation will still exit non-zero when the takeout dir is
missing, exactly as the pre-T012 surface does.

RED EXPECTATION (T011 phase, before T012 lands):

* Scenarios 1, 2, 3: ``--department`` is not recognised → typer emits
  "No such option: --department" before any alias resolution happens.
  No deprecation warning fires anywhere. Scenario 1 expects the
  warning text → RED. Scenarios 2/3 already pass vacuously, BUT
  scenarios 2/3 also expect ``--department`` to be a valid option for
  exit ≠ "No such option" — which we assert weakly so RED remains
  legible.
* Scenario 4: ``--department`` rejected with single-option error that
  mentions only ``--department``, not ``--channel`` → RED on the
  "both names in stderr" assertion.

T012 (rename + resolve_alias wiring in cli/collect.py) flips all four
to GREEN.

References:
    specs/021-cli-vocabulary-consistency/spec.md US1 acceptance scenarios.
    specs/021-cli-vocabulary-consistency/contracts/cli-options.md §3-§5.
    specs/021-cli-vocabulary-consistency/tasks.md T011.
    src/tube_scout/cli/_deprecation.py — byte-identical warning text source.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parents[2]

#: The exact deprecation warning line (newline-terminated in production
#: but assertion uses substring match — newline omitted here so the
#: assertion does not depend on capture mode).
#:
#: This string is *byte-identical* to what
#: ``tube_scout.cli._deprecation._emit_warning`` writes; if either side
#: drifts the assertion fails — by design.
_DEPRECATION_WARNING_LINE = (
    "--channel is deprecated; use --department instead. "
    "Removal scheduled for 0.7.0."
)

#: Nonexistent path used as the ``--takeout-dir`` argument. The post-T012
#: ingest pipeline will fail-fast on this once alias resolution
#: succeeds — that's fine; the assertion only inspects stderr for the
#: warning, not the exit code.
_FAKE_TAKEOUT_DIR = "/tmp/spec021-fixture-nonexistent"


def _resolve_cli() -> str:
    """Locate the ``tube-scout`` console script for the test subprocess.

    Prefers the ``.venv/bin/tube-scout`` shipped by ``uv sync`` so the
    test is hermetic against the operator's ``$PATH``. Falls back to
    ``python -m tube_scout.cli.main`` if the script is unavailable.
    """
    venv_bin = Path(sys.executable).parent / "tube-scout"
    if venv_bin.exists() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    return f"{sys.executable} -m tube_scout.cli.main"


def _run(
    argv: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Invoke ``tube-scout collect ingest`` with the given argv tail.

    Returns the completed process; the caller asserts on stderr /
    returncode.  ``check=False`` because RED phase expects non-zero
    exits.  ``timeout=30`` is plenty for the parser path the test
    exercises (the takeout-dir failure path is local and synchronous).
    """
    full_argv = [_resolve_cli(), "collect", "ingest", *argv]
    return subprocess.run(  # noqa: S603 — argv is built from internal constants
        full_argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=str(REPO_ROOT),
        env=env if env is not None else os.environ.copy(),
    )


def test_scenario_1_channel_alias_emits_deprecation_warning() -> None:
    """US1 scenario 1 — ``--channel`` legacy invocation warns on stderr.

    Operator upgrades from 0.6.1 → 0.6.2 without changing scripts.
    Calling ``tube-scout collect ingest --channel nursing
    --takeout-dir ...`` must still work, with a single-line stderr
    deprecation warning. Exit code is intentionally NOT asserted (the
    fake takeout-dir guarantees a non-zero ingest exit either way) —
    the contract under test is *warning emission*, not pipeline
    success.

    Pre-T012 RED: ``--channel`` is the only recognised option today, so
    the command parses successfully and runs into a "takeout-dir does
    not exist" error WITHOUT emitting any deprecation warning. The
    assertion that the warning text appears in stderr fails.
    """
    result = _run([
        "--channel", "nursing",
        "--takeout-dir", _FAKE_TAKEOUT_DIR,
    ])

    assert _DEPRECATION_WARNING_LINE in result.stderr, (
        "Spec 021 FR-003 / US1 scenario 1: --channel invocation must "
        f"emit the deprecation warning {_DEPRECATION_WARNING_LINE!r} "
        f"on stderr.\nactual stderr:\n{result.stderr}"
    )


def test_scenario_2_department_alias_is_silent() -> None:
    """US1 scenario 2 — ``--department`` (canonical) emits no warning.

    The new canonical surface MUST NOT emit a deprecation warning.
    Same fake-takeout-dir trick: we don't care that the ingest fails
    afterwards, only that stderr contains no deprecation line up to
    that failure.

    Pre-T012 RED: typer fails with "No such option: --department"
    because the canonical option does not exist yet. stderr contains
    that error message but no deprecation warning either — so the
    "no warning" assertion alone is vacuously satisfied. To keep RED
    legible, we additionally assert ``--department`` is a recognised
    option (no "No such option" in stderr) — that part fails pre-T012.
    """
    result = _run([
        "--department", "nursing",
        "--takeout-dir", _FAKE_TAKEOUT_DIR,
    ])

    assert _DEPRECATION_WARNING_LINE not in result.stderr, (
        "Spec 021 US1 scenario 2: --department (canonical) must NOT "
        f"emit the deprecation warning.\nactual stderr:\n{result.stderr}"
    )
    assert "No such option: --department" not in result.stderr, (
        "Spec 021 FR-001: --department must be a recognised option on "
        f"`collect ingest`.\nactual stderr:\n{result.stderr}"
    )


def test_scenario_3_env_var_suppresses_warning() -> None:
    """US1 scenario 3 — ``TUBE_SCOUT_NO_DEPRECATION_WARN=1`` silences.

    Cron / strict-stderr CI invocations need to keep using ``--channel``
    during the 0.6.x deprecation window without their stderr capture
    failing. The env var suppresses the warning while keeping behaviour
    otherwise identical.

    To make the suppress contract testable in isolation, the test runs
    ``--channel nursing`` twice — once with the suppress env var, once
    without — and asserts BOTH directions of the contract:

    * Without the env var: warning text MUST appear in stderr (the
      suppress would be vacuous if there were nothing to suppress).
    * With the env var: warning text MUST NOT appear in stderr.

    Pre-T012 RED: neither invocation emits the warning (the deprecation
    alias plumbing does not exist yet), so the "without env var ->
    warning appears" assertion fails. Once T012 lands, both halves
    GREEN together.
    """
    # Reference call: env var NOT set → warning must appear.
    env_without = os.environ.copy()
    env_without.pop("TUBE_SCOUT_NO_DEPRECATION_WARN", None)
    ref = _run(
        ["--channel", "nursing", "--takeout-dir", _FAKE_TAKEOUT_DIR],
        env=env_without,
    )
    assert _DEPRECATION_WARNING_LINE in ref.stderr, (
        "Spec 021 FR-003 baseline for US1 scenario 3: without the "
        "suppress env var, --channel invocation must emit the "
        f"warning {_DEPRECATION_WARNING_LINE!r}.\n"
        f"actual stderr:\n{ref.stderr}"
    )

    # Suppress call: env var set → warning must NOT appear.
    env_with = os.environ.copy()
    env_with["TUBE_SCOUT_NO_DEPRECATION_WARN"] = "1"
    suppressed = _run(
        ["--channel", "nursing", "--takeout-dir", _FAKE_TAKEOUT_DIR],
        env=env_with,
    )
    assert _DEPRECATION_WARNING_LINE not in suppressed.stderr, (
        "Spec 021 FR-004 / US1 scenario 3: "
        "TUBE_SCOUT_NO_DEPRECATION_WARN=1 must suppress the "
        f"deprecation warning.\nactual stderr:\n{suppressed.stderr}"
    )


def test_scenario_4_conflict_both_options_exits_two() -> None:
    """US1 scenario 4 — both options together → exit 2 + both names.

    Operator-error case: ``--channel nursing --department nursing``
    must surface as an unambiguous error, not silently take one of the
    two. Contract §5 requires exit code 2 and an error message that
    mentions BOTH option names so the operator can fix the call site.

    Pre-T012 RED: typer reports "No such option: --department" with
    only ``--department`` in stderr — the "both names" assertion
    fails.
    """
    result = _run([
        "--channel", "nursing",
        "--department", "nursing",
        "--takeout-dir", _FAKE_TAKEOUT_DIR,
    ])

    assert result.returncode == 2, (
        "Spec 021 FR-005 / US1 scenario 4: conflict invocation must "
        f"exit with code 2; got exit={result.returncode}.\n"
        f"stderr:\n{result.stderr}"
    )
    assert "--channel" in result.stderr, (
        "Spec 021 FR-005 / US1 scenario 4: conflict error must "
        f"mention --channel.\nactual stderr:\n{result.stderr}"
    )
    assert "--department" in result.stderr, (
        "Spec 021 FR-005 / US1 scenario 4: conflict error must "
        f"mention --department.\nactual stderr:\n{result.stderr}"
    )
