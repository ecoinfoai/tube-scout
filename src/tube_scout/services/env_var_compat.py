"""Env-var rename compatibility helpers — spec 024 Phase 7 / FR-030.

Spec 024 renames the YouTube channel ID env var from
``TUBE_SCOUT_CHANNEL_ID_<ALIAS>`` to
``TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>`` so the *channel ID* concept is
unambiguous against the *department alias* concept (spec 021 vocabulary
cutover). The 0.7.0 release ships the new name as authoritative and
falls back to the old name with a one-line stderr deprecation warning;
0.7.1 removes the fallback entirely.

Constitution VI (Secrets): this module reads env-var *names* only — no
secret material is logged or persisted. The stderr warning identifies
the env-var name, never the value.
"""

from __future__ import annotations

import os
import sys

NEW_ENV_PREFIX: str = "TUBE_SCOUT_YOUTUBE_CHANNEL_ID_"
OLD_ENV_PREFIX: str = "TUBE_SCOUT_CHANNEL_ID_"

# Module-level dedupe so the deprecation warning fires at most once per
# alias per process. Avoids spamming stderr when the resolver is invoked
# from a hot loop (e.g. per-video collect ingest).
_WARNED_ALIASES: set[str] = set()


def resolve_youtube_channel_id_env(alias: str) -> str | None:
    """Resolve the YouTube channel ID env var with 0.7.1 deprecation fallback.

    Tries the new name first
    (``TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS_UPPER>``); when absent,
    falls back to the old name (``TUBE_SCOUT_CHANNEL_ID_<ALIAS_UPPER>``)
    and emits a one-line stderr deprecation warning naming both env vars
    plus the 0.7.1 removal version.

    Args:
        alias: Department alias (lowercase, e.g. ``"nursing"``). The
            uppercase suffix is derived via ``alias.upper()``.

    Returns:
        The env-var value when either name is set, else ``None``.

    Raises:
        ValueError: ``alias`` is empty.
    """
    if not alias:
        raise ValueError("alias must be a non-empty string")

    suffix = alias.upper()
    new_name = f"{NEW_ENV_PREFIX}{suffix}"
    old_name = f"{OLD_ENV_PREFIX}{suffix}"

    new_value = os.environ.get(new_name)
    if new_value is not None:
        return new_value

    old_value = os.environ.get(old_name)
    if old_value is None:
        return None

    _emit_deprecation_warning(
        alias=alias, old_name=old_name, new_name=new_name
    )
    return old_value


def _emit_deprecation_warning(
    *, alias: str, old_name: str, new_name: str
) -> None:
    """Write a single deprecation warning to stderr (one per alias / process).

    The message names both env vars and the 0.7.1 removal version so
    operators can grep for either token and find the migration path.
    """
    if alias in _WARNED_ALIASES:
        return
    _WARNED_ALIASES.add(alias)
    sys.stderr.write(
        f"env var {old_name} is deprecated; "
        f"rename to {new_name} (0.7.1 정식 제거)\n"
    )
