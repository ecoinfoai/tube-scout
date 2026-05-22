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
