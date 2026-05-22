"""Single source-of-truth for the channel-id disambiguation phrasing.

Spec 021 FR-006 / FR-007 require this exact string to appear byte-
identical across five operator-facing surfaces: CLI option help,
environment-variable docstrings / help, OAuth error message, the
``tube-scout doctor`` env-var check row, and operator-facing markdown
(quickstart, README, migration guide).

Python surfaces import this constant. Markdown surfaces literal-copy
the string; their parity is enforced by
``tests/contract/test_channel_id_disambiguation.py`` (added later in
spec 021 Phase 5).
"""

CHANNEL_ID_DISAMBIGUATION: str = "YouTube channel ID (not a department alias)"
