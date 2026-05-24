"""Unit tests for baseline_yaml_loader service (spec 024 T006 RED).

Spec 024 wires operator-facing baseline phrase overrides through a new
YAML surface at ``data/<dept>/02_analyze/reuse/baseline.yaml``. The
loader is the boundary that:

* gracefully tolerates a missing file (empty config),
* validates the YAML against :class:`BaselineYAMLConfig`,
* supports atomic append (tmp+rename) and idempotent duplicate detection,
* supports remove with boolean return semantics.

The tests will fail at import time until the service + model lands,
satisfying Constitution §4.1 RED-step requirement.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tube_scout.services.baseline_yaml_loader import (
    append_phrase,
    load_baseline_overrides,
    remove_phrase,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _baseline_path(dept_dir: Path) -> Path:
    """Return the canonical baseline.yaml path under ``dept_dir``."""
    return dept_dir / "02_analyze" / "reuse" / "baseline.yaml"


def _write_baseline(dept_dir: Path, content: str) -> Path:
    """Write a baseline YAML file under the canonical path."""
    path = _baseline_path(dept_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# load_baseline_overrides
# ---------------------------------------------------------------------------


def test_load_missing_returns_empty(tmp_path: Path) -> None:
    """Missing file → empty BaselineYAMLConfig (graceful)."""
    config = load_baseline_overrides(tmp_path / "nursing")
    assert config.professors == {}


def test_load_valid_yaml(tmp_path: Path) -> None:
    """Valid YAML → parsed into BaselineYAMLConfig with all fields."""
    dept = tmp_path / "nursing"
    _write_baseline(
        dept,
        """\
professors:
  professor_kjeong:
    additional_phrases:
      - "오늘 강의에 오신 여러분 환영합니다"
      - "지난주 복습"
    removed_auto_phrases:
      - "외상성 뇌손상의 정의는"
""",
    )

    config = load_baseline_overrides(dept)

    assert "professor_kjeong" in config.professors
    prof = config.professors["professor_kjeong"]
    assert "오늘 강의에 오신 여러분 환영합니다" in prof.additional_phrases
    assert "지난주 복습" in prof.additional_phrases
    assert "외상성 뇌손상의 정의는" in prof.removed_auto_phrases


def test_load_invalid_yaml_raises_value_error(tmp_path: Path) -> None:
    """Malformed YAML → ValueError with details."""
    dept = tmp_path / "nursing"
    _write_baseline(dept, "this: is: not: : valid: yaml:")

    with pytest.raises(ValueError):
        load_baseline_overrides(dept)


# ---------------------------------------------------------------------------
# append_phrase
# ---------------------------------------------------------------------------


def test_append_phrase_atomic(tmp_path: Path) -> None:
    """append_phrase persists the phrase under the professor's additional_phrases.

    Atomicity: the function must use a tmp+rename pattern so that a
    partial write never appears as the final baseline.yaml. We verify
    end-state correctness here; the tmp file machinery is internal.
    """
    dept = tmp_path / "nursing"

    append_phrase(dept, "professor_kjeong", "오늘은 신경계입니다")

    config = load_baseline_overrides(dept)
    assert "professor_kjeong" in config.professors
    assert (
        "오늘은 신경계입니다"
        in config.professors["professor_kjeong"].additional_phrases
    )

    # Append a second time for a new phrase — both must be present.
    append_phrase(dept, "professor_kjeong", "다음 시간에는")
    config = load_baseline_overrides(dept)
    assert len(
        config.professors["professor_kjeong"].additional_phrases
    ) == 2


def test_append_phrase_duplicate_noop(tmp_path: Path) -> None:
    """Appending the same phrase twice must leave a single occurrence."""
    dept = tmp_path / "nursing"

    append_phrase(dept, "professor_kjeong", "안녕하세요 반갑습니다")
    append_phrase(dept, "professor_kjeong", "안녕하세요 반갑습니다")

    config = load_baseline_overrides(dept)
    phrases = config.professors["professor_kjeong"].additional_phrases
    assert phrases.count("안녕하세요 반갑습니다") == 1


def test_remove_phrase_returns_true_when_present(tmp_path: Path) -> None:
    """remove_phrase returns True after removing a present phrase."""
    dept = tmp_path / "nursing"
    append_phrase(dept, "professor_kjeong", "삭제 대상 문장")

    result = remove_phrase(dept, "professor_kjeong", "삭제 대상 문장")
    assert result is True

    config = load_baseline_overrides(dept)
    if "professor_kjeong" in config.professors:
        assert (
            "삭제 대상 문장"
            not in config.professors["professor_kjeong"].additional_phrases
        )


def test_remove_phrase_returns_false_when_absent(tmp_path: Path) -> None:
    """remove_phrase returns False when the phrase is not in the corpus."""
    dept = tmp_path / "nursing"
    # Pre-seed a different phrase so the professor row exists.
    append_phrase(dept, "professor_kjeong", "다른 문장")

    result = remove_phrase(dept, "professor_kjeong", "없는 문장")
    assert result is False
