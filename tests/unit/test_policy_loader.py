"""Unit tests for policy_loader service (T009 RED + spec 024 T005 RED).

Tests validate that load_policy correctly loads policy.yaml, rejects
invalid configurations with actionable English messages, and fails fast
on missing files.

Spec 024 (T005) extends the loader with:

* repo-default loading (``config/reuse-policy.default.yaml``).
* optional department override deep-merge (partial keys → default).
* Pydantic validators for the spec 024 vocabulary
  (suspicion_score_weights sum=100, grade_thresholds descending,
  blend_weights sum=1.0).
* fast-fail on missing repo default + invalid YAML.
"""

import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from tube_scout.services.policy_loader import (
    load_policy,
    load_policy_for_department,
)


def _write_policy(tmp_path: Path, content: str) -> Path:
    project_dir = tmp_path / "project"
    analyze_dir = project_dir / "02_analyze" / "content"
    analyze_dir.mkdir(parents=True)
    (analyze_dir / "policy.yaml").write_text(textwrap.dedent(content))
    return project_dir


_VALID_YAML = """\
    layer_a_min_seconds: 60
    layer_c_evolution_band: [0.60, 0.75]
    matching_cosine_cull: 0.55
    pattern_whole_threshold_ratio: 0.50
    composite_weights:
      i1: 0.20
      i2: 0.20
      i3: 0.10
      i4: 0.05
      i5: 0.05
      i6: 0.20
      i7: 0.10
      i8: 0.10
"""


def test_load_valid_yaml(tmp_path: Path) -> None:
    """load_policy returns a PolicyConfig with correct field values."""
    project_dir = _write_policy(tmp_path, _VALID_YAML)
    policy = load_policy(project_dir)
    assert policy.layer_a_min_seconds == 60.0
    assert policy.layer_c_evolution_band == (0.60, 0.75)
    assert policy.matching_cosine_cull == 0.55
    assert policy.pattern_whole_threshold_ratio == 0.50
    assert abs(sum(policy.composite_weights.values()) - 1.0) < 0.01


def test_missing_file_actionable_message(tmp_path: Path) -> None:
    """FileNotFoundError message points to the CLI recovery command."""
    empty_project = tmp_path / "empty_project"
    empty_project.mkdir()
    with pytest.raises(FileNotFoundError) as exc_info:
        load_policy(empty_project)
    assert "tube-scout content policy show > policy.yaml" in str(exc_info.value)


def test_invalid_composite_weights_sum(tmp_path: Path) -> None:
    """ValueError is raised when composite_weights deviate from 1.0 by >0.01."""
    yaml = """\
        layer_a_min_seconds: 60
        layer_c_evolution_band: [0.60, 0.75]
        matching_cosine_cull: 0.55
        pattern_whole_threshold_ratio: 0.50
        composite_weights:
          i1: 0.20
          i2: 0.20
          i3: 0.10
          i4: 0.05
          i5: 0.05
          i6: 0.20
          i7: 0.10
          i8: 0.05
    """
    project_dir = _write_policy(tmp_path, yaml)
    with pytest.raises(ValueError) as exc_info:
        load_policy(project_dir)
    msg = str(exc_info.value)
    assert "composite_weights" in msg
    assert "1.0" in msg


def test_invalid_evolution_band(tmp_path: Path) -> None:
    """ValueError is raised when layer_c_evolution_band violates 0 <= low < high <= 1."""
    yaml = """\
        layer_a_min_seconds: 60
        layer_c_evolution_band: [0.80, 0.60]
        matching_cosine_cull: 0.55
        pattern_whole_threshold_ratio: 0.50
        composite_weights:
          i1: 0.20
          i2: 0.20
          i3: 0.10
          i4: 0.05
          i5: 0.05
          i6: 0.20
          i7: 0.10
          i8: 0.10
    """
    project_dir = _write_policy(tmp_path, yaml)
    with pytest.raises(ValueError) as exc_info:
        load_policy(project_dir)
    assert "layer_c_evolution_band" in str(exc_info.value)


def test_negative_layer_a_threshold(tmp_path: Path) -> None:
    """ValueError is raised when layer_a_min_seconds <= 0."""
    yaml = """\
        layer_a_min_seconds: -1
        layer_c_evolution_band: [0.60, 0.75]
        matching_cosine_cull: 0.55
        pattern_whole_threshold_ratio: 0.50
        composite_weights:
          i1: 0.20
          i2: 0.20
          i3: 0.10
          i4: 0.05
          i5: 0.05
          i6: 0.20
          i7: 0.10
          i8: 0.10
    """
    project_dir = _write_policy(tmp_path, yaml)
    with pytest.raises(ValueError):
        load_policy(project_dir)


# ---------------------------------------------------------------------------
# Spec 024 T005 — repo default + department override + new validators
# ---------------------------------------------------------------------------


_REPO_DEFAULT_YAML = """\
layer_a:
  min_contiguous_seconds: 30
layer_b:
  bootstrap_videos: 5
  bootstrap_phrase_min_occurrence: 3
layer_c:
  evolution_band: [0.60, 0.75]
  gradual_dispersion_threshold: 0.7
  gradual_position_threshold: 0.6
  cut_paste_dispersion_threshold: 0.4
  cut_paste_position_threshold: 0.3
layer_d:
  apply_phrase_whitelist: true
  apply_pair_whitelist: true
suspicion_score_weights:
  i1: 25.0
  i2: 20.0
  i3: 10.0
  i4: 5.0
  i5: 5.0
  i6: 15.0
  i7: 10.0
  i8: 10.0
grade_thresholds:
  critical: 80
  high: 60
  moderate: 40
blend_weights:
  subtitle: 0.5
  fingerprint: 0.5
"""


def _write_repo_default(repo_root: Path, content: str) -> Path:
    """Write a repo-default policy YAML under ``config/`` and return the path."""
    config_dir = repo_root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "reuse-policy.default.yaml"
    path.write_text(textwrap.dedent(content))
    return path


def _write_dept_override(data_root: Path, alias: str, content: str) -> Path:
    """Write a department override at the new spec 024 path."""
    dept_dir = data_root / alias / "02_analyze" / "reuse"
    dept_dir.mkdir(parents=True, exist_ok=True)
    path = dept_dir / "policy.yaml"
    path.write_text(textwrap.dedent(content))
    return path


def test_load_repo_default_only(tmp_path: Path) -> None:
    """Loading with no department alias returns the repo default verbatim."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    _write_repo_default(repo_root, _REPO_DEFAULT_YAML)

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        policy = load_policy_for_department(None)

    assert policy.layer_a_min_seconds == 30.0
    assert policy.layer_b_bootstrap_videos == 5
    assert policy.layer_b_bootstrap_phrase_min_occurrence == 3
    assert policy.suspicion_score_weights["i1"] == 25.0
    assert policy.grade_thresholds["critical"] == 80
    assert policy.blend_weights["subtitle"] == 0.5


def test_load_with_department_override_merges_partial(tmp_path: Path) -> None:
    """Partial override merges into the repo default key-by-key."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    _write_repo_default(repo_root, _REPO_DEFAULT_YAML)
    _write_dept_override(
        data_root,
        "nursing",
        """\
        layer_a:
          min_contiguous_seconds: 15
        blend_weights:
          subtitle: 0.3
          fingerprint: 0.7
        """,
    )

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        policy = load_policy_for_department("nursing")

    # Overridden values
    assert policy.layer_a_min_seconds == 15.0
    assert policy.blend_weights["subtitle"] == 0.3
    assert policy.blend_weights["fingerprint"] == 0.7
    # Untouched defaults still present
    assert policy.layer_b_bootstrap_videos == 5
    assert policy.grade_thresholds["critical"] == 80
    assert policy.suspicion_score_weights["i1"] == 25.0


def test_load_validator_sum_check_suspicion_weights(tmp_path: Path) -> None:
    """suspicion_score_weights must sum to 100; deviation raises ValueError."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    bad_yaml = _REPO_DEFAULT_YAML.replace("i1: 25.0", "i1: 99.0")
    _write_repo_default(repo_root, bad_yaml)

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        with pytest.raises(ValueError) as exc_info:
            load_policy_for_department(None)
    msg = str(exc_info.value)
    assert "suspicion_score_weights" in msg
    assert "100" in msg


def test_load_validator_grade_threshold_order(tmp_path: Path) -> None:
    """grade_thresholds must be strictly descending critical>high>moderate>0."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    bad_yaml = _REPO_DEFAULT_YAML.replace("critical: 80", "critical: 50")
    _write_repo_default(repo_root, bad_yaml)

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        with pytest.raises(ValueError) as exc_info:
            load_policy_for_department(None)
    assert "grade_thresholds" in str(exc_info.value)


def test_load_validator_blend_weights_sum(tmp_path: Path) -> None:
    """blend_weights.subtitle + .fingerprint must sum to 1.0."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    bad_yaml = _REPO_DEFAULT_YAML.replace("subtitle: 0.5", "subtitle: 0.7")
    _write_repo_default(repo_root, bad_yaml)

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        with pytest.raises(ValueError) as exc_info:
            load_policy_for_department(None)
    assert "blend_weights" in str(exc_info.value)


def test_load_missing_repo_default_raises(tmp_path: Path) -> None:
    """Missing repo default → FileNotFoundError with actionable message."""
    repo_root = tmp_path / "no_config_repo"
    repo_root.mkdir()
    data_root = tmp_path / "data"

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        with pytest.raises(FileNotFoundError) as exc_info:
            load_policy_for_department(None)
    assert "config/reuse-policy.default.yaml" in str(exc_info.value)


def test_load_invalid_yaml_raises_value_error(tmp_path: Path) -> None:
    """Malformed YAML → ValueError with parse details."""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    _write_repo_default(repo_root, "this: is: not: valid: yaml:")

    with patch(
        "tube_scout.services.policy_loader._resolve_repo_root",
        return_value=repo_root,
    ), patch(
        "tube_scout.services.policy_loader._resolve_data_root",
        return_value=data_root,
    ):
        with pytest.raises(ValueError):
            load_policy_for_department(None)


def test_invalid_pattern_ratio(tmp_path: Path) -> None:
    """ValueError is raised when pattern_whole_threshold_ratio is outside (0, 1)."""
    yaml = """\
        layer_a_min_seconds: 60
        layer_c_evolution_band: [0.60, 0.75]
        matching_cosine_cull: 0.55
        pattern_whole_threshold_ratio: 1.5
        composite_weights:
          i1: 0.20
          i2: 0.20
          i3: 0.10
          i4: 0.05
          i5: 0.05
          i6: 0.20
          i7: 0.10
          i8: 0.10
    """
    project_dir = _write_policy(tmp_path, yaml)
    with pytest.raises(ValueError):
        load_policy(project_dir)
