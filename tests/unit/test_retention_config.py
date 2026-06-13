"""Unit tests for ``RetentionConfig`` (spec 025 T015 RED).

Pins the retention thresholds model: defaults 90/365/1825 (the numbers in
``docs/data-retention-policy.md``), each field ``> 0``, and that
``Settings`` exposes a ``retention`` sub-model that round-trips through a
config.json-style override dict.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tube_scout.models.config import RetentionConfig, Settings


def test_retention_config_defaults() -> None:
    cfg = RetentionConfig()
    assert cfg.tier1_days == 90
    assert cfg.tier2_days == 365
    assert cfg.tier3_days == 1825


@pytest.mark.parametrize("field", ["tier1_days", "tier2_days", "tier3_days"])
@pytest.mark.parametrize("bad", [0, -1, -90])
def test_retention_config_rejects_non_positive(field: str, bad: int) -> None:
    with pytest.raises(ValidationError):
        RetentionConfig(**{field: bad})


def test_settings_has_retention_default() -> None:
    settings = Settings()
    assert isinstance(settings.retention, RetentionConfig)
    assert settings.retention.tier1_days == 90
    assert settings.retention.tier2_days == 365
    assert settings.retention.tier3_days == 1825


def test_settings_retention_override_round_trips() -> None:
    payload = {
        "retention": {
            "tier1_days": 30,
            "tier2_days": 180,
            "tier3_days": 900,
        }
    }
    settings = Settings(**payload)
    assert settings.retention.tier1_days == 30
    assert settings.retention.tier2_days == 180
    assert settings.retention.tier3_days == 900
    # Round-trip back to a dict and reconstruct.
    again = Settings(**settings.model_dump())
    assert again.retention.tier2_days == 180
