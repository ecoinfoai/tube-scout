"""Deprecation alias helpers — spec 021.

This module is a placeholder created in spec 021 Phase 1 (T004). The
actual helper implementations (``resolve_alias``, ``_emit_warning``,
``_quiet_flag_present``) land in T008 per the plan at
``specs/021-cli-vocabulary-consistency/plan.md`` and the contract at
``specs/021-cli-vocabulary-consistency/contracts/cli-options.md``.

Spec 021 mandates that the CLI option ``--channel <alias>`` (deprecated
in 0.6.2, removed in 0.7.0) be received alongside the canonical
``--department <alias>`` form and that the helpers in this module
resolve the pair into a single ``alias`` string, emitting a one-line
stderr deprecation warning when the deprecated form is used.
"""

from __future__ import annotations

import os
import sys

import typer


def resolve_alias(
    *,
    department: str | None,
    channel: str | None,
    new_flag: str = "--department",
    old_flag: str = "--channel",
    removal_version: str = "0.7.0",
) -> str:
    """Resolve the department alias from the ``--department`` option.

    Spec 024 Phase 7 (0.7.0 cutover) removed the ``--channel`` alias.
    Any caller that still passes ``channel != None`` receives a hard
    typer error with a one-line "Use ``--department`` instead" hint;
    the resolver no longer falls through to the legacy value.

    Args:
        department: Value from the canonical ``--department`` option.
        channel: Value from the now-removed ``--channel`` alias. Must
            be ``None`` — any other value triggers the rejection path.
        new_flag: Canonical flag name (for messages).
        old_flag: Removed flag name (for messages).
        removal_version: Release in which ``old_flag`` was removed.

    Returns:
        The resolved alias string.

    Raises:
        typer.BadParameter: If ``channel`` is non-None (spec 024
            cutover) or if neither option was provided.
    """
    if channel is not None:
        raise typer.BadParameter(
            f"Use `{new_flag}` instead — `{old_flag}` was removed in "
            f"{removal_version} (spec 024 cutover; see "
            "docs/migration-channel-to-department.md)."
        )
    if department is not None:
        return department
    raise typer.BadParameter(
        f"{new_flag} <alias> is required."
    )


def _emit_warning(*, old_flag: str, new_flag: str, removal: str) -> None:
    """Write deprecation warning to stderr unless suppressed."""
    if os.environ.get("TUBE_SCOUT_NO_DEPRECATION_WARN") == "1":
        return
    if _quiet_flag_present():
        return
    sys.stderr.write(
        f"{old_flag} is deprecated; use {new_flag} instead. "
        f"Removal scheduled for {removal}.\n"
    )


def _quiet_flag_present() -> bool:
    """Return True if --quiet appears in sys.argv[1:]."""
    return "--quiet" in sys.argv[1:]
