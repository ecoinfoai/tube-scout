"""Pydantic v2 models for spec 024 baseline.yaml operator overrides.

The baseline corpus is bootstrapped automatically (spec 011 권위:
earliest 5 videos per professor, phrases occurring in ≥3/5 → seed).
Operators then add/remove phrases manually via
``data/<dept>/02_analyze/reuse/baseline.yaml`` so the corpus stays
honest as a new academic year arrives.

These models are intentionally minimal — they describe the YAML
schema documented in ``contracts/baseline_yaml_schema.md``. The
loader (``services/baseline_yaml_loader.py``) handles atomic write
and graceful-missing semantics; this module is the typed boundary.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ProfessorBaselineOverride(BaseModel):
    """Operator-curated baseline phrases for a single professor.

    Attributes:
        additional_phrases: Manually-added baseline phrases that the
            operator confirms as habitual greetings/transitions. These
            are added to the auto-bootstrapped corpus (set union).
        removed_auto_phrases: Auto-bootstrapped phrases that the
            operator confirms are NOT baseline (e.g. a lecture-topic
            term that happened to repeat across the earliest 5 videos).
            These are subtracted from the auto corpus (set difference).
    """

    model_config = {"frozen": True}

    additional_phrases: list[str] = Field(default_factory=list)
    removed_auto_phrases: list[str] = Field(default_factory=list)


class BaselineYAMLConfig(BaseModel):
    """Root model for ``data/<dept>/02_analyze/reuse/baseline.yaml``.

    Attributes:
        professors: Mapping of ``professor_id`` (spec 011
            ``professor_pool.professor_id``) → per-professor override
            block. Empty when the operator has not yet curated the
            corpus.
    """

    model_config = {"frozen": True}

    professors: dict[str, ProfessorBaselineOverride] = Field(
        default_factory=dict
    )
