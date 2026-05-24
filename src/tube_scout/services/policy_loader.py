"""Policy loader service for spec 011 / spec 024 layer-defense configuration.

Loads policy YAML and validates it into a :class:`PolicyConfig`.
Two surfaces are exposed:

* :func:`load_policy` — legacy spec 011 entry that takes a project
  directory and reads ``02_analyze/content/policy.yaml`` from it.
  Preserved for backward compatibility with ``cli/content.py``
  callers; do not use for new spec 024 code paths.
* :func:`load_policy_for_department` — spec 024 entry that takes a
  department alias, merges the repo default
  (``config/reuse-policy.default.yaml``) with the optional learner
  override (``data/<dept>/02_analyze/reuse/policy.yaml``, with a
  legacy fallback at ``02_analyze/content/policy.yaml`` that emits
  a one-line stderr deprecation warning), and validates the merged
  dict via :class:`PolicyConfig`.

All validation errors include actionable English messages.
"""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from tube_scout.models.reuse_v2 import PolicyConfig

# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------

_LEGACY_POLICY_RELATIVE_PATH = Path("02_analyze") / "content" / "policy.yaml"
_DEPT_POLICY_RELATIVE_PATH = Path("02_analyze") / "reuse" / "policy.yaml"
_REPO_DEFAULT_RELATIVE_PATH = Path("config") / "reuse-policy.default.yaml"

# Nested-YAML → flat PolicyConfig field name mapping. Spec 024 YAML
# groups fields under ``layer_a:`` / ``layer_b:`` / ``layer_c:`` /
# ``layer_d:`` for operator readability; the model surface keeps the
# original spec 011 flat field names so downstream consumers do not
# need to thread a nested dict.
_NESTED_FLATTEN_MAP: dict[str, dict[str, str]] = {
    "layer_a": {
        "min_contiguous_seconds": "layer_a_min_seconds",
    },
    "layer_b": {
        "bootstrap_videos": "layer_b_bootstrap_videos",
        "bootstrap_phrase_min_occurrence":
            "layer_b_bootstrap_phrase_min_occurrence",
    },
    "layer_c": {
        "evolution_band": "layer_c_evolution_band",
        "gradual_dispersion_threshold":
            "layer_c_gradual_dispersion_threshold",
        "gradual_position_threshold":
            "layer_c_gradual_position_threshold",
        "cut_paste_dispersion_threshold":
            "layer_c_cut_paste_dispersion_threshold",
        "cut_paste_position_threshold":
            "layer_c_cut_paste_position_threshold",
    },
    "layer_d": {
        "apply_phrase_whitelist": "layer_d_apply_phrase_whitelist",
        "apply_pair_whitelist": "layer_d_apply_pair_whitelist",
    },
}


# ---------------------------------------------------------------------------
# Path resolution (overridable by tests via monkey-patch)
# ---------------------------------------------------------------------------


def _resolve_repo_root() -> Path:
    """Return the repository root used to locate the default policy.

    Resolution: walk up from this file (``src/tube_scout/services/``)
    by four parents → repo root. Kept as a separate function so tests
    can monkey-patch it without spawning a subprocess.
    """
    return Path(__file__).resolve().parents[3]


def _resolve_data_root() -> Path:
    """Return the data root that holds per-department subdirectories.

    Defaults to ``<repo_root>/data``. Tests monkey-patch this so they
    can stage isolated department fixtures in ``tmp_path``.
    """
    return _resolve_repo_root() / "data"


# ---------------------------------------------------------------------------
# Spec 011 era legacy entry — preserved for backward compatibility
# ---------------------------------------------------------------------------


def load_policy(project_dir: Path) -> PolicyConfig:
    """Read and validate the project policy YAML file (spec 011 era).

    Looks for ``02_analyze/content/policy.yaml`` relative to
    ``project_dir``. Delegates field-level validation (composite_weights
    sum, band bounds, threshold ranges) to the PolicyConfig Pydantic
    model.

    This is the legacy entry point for ``cli/content.py`` callers
    (spec 011 wave). New spec 024 code paths should use
    :func:`load_policy_for_department` instead so they pick up the
    repo default + department override layering.

    Args:
        project_dir: Root directory of the tube-scout project job.

    Returns:
        Validated PolicyConfig instance with all thresholds and weights.

    Raises:
        TypeError: If project_dir is not a Path.
        FileNotFoundError: If the policy file does not exist, with a
            message pointing to the CLI recovery command.
        ValueError: If any policy value is out of valid range (propagated
            from PolicyConfig validators).
    """
    if not isinstance(project_dir, Path):
        raise TypeError(
            f"project_dir must be a Path, got {type(project_dir).__name__}"
        )

    policy_path = project_dir / _LEGACY_POLICY_RELATIVE_PATH
    if not policy_path.exists():
        raise FileNotFoundError(
            f"Policy file not found: {policy_path}. "
            "Generate a default policy with: "
            "tube-scout content policy show > policy.yaml"
        )

    raw = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}

    # Normalise layer_c_evolution_band from list → tuple for Pydantic
    if "layer_c_evolution_band" in raw and isinstance(
        raw["layer_c_evolution_band"], list
    ):
        raw["layer_c_evolution_band"] = tuple(raw["layer_c_evolution_band"])

    try:
        return PolicyConfig(**raw)
    except Exception as exc:
        raise ValueError(
            f"Invalid policy configuration in {policy_path}: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Spec 024 — repo default + department override + flattening
# ---------------------------------------------------------------------------


def load_policy_for_department(
    department_alias: str | None = None,
) -> PolicyConfig:
    """Load the repo default policy + optional department override.

    Resolution order per ``contracts/policy_yaml_schema.md`` §Loader:

    1. Read ``config/reuse-policy.default.yaml`` from the repo root.
       Missing → ``FileNotFoundError`` with the exact path.
    2. If ``department_alias`` is supplied:

       - Try the new authoritative path
         ``data/<dept>/02_analyze/reuse/policy.yaml``.
       - On miss, fall back to the legacy spec 011 path
         ``data/<dept>/02_analyze/content/policy.yaml`` and emit a
         one-line stderr deprecation warning (the legacy path is
         scheduled for removal in 0.7.1).
       - Both absent → use the repo default only (graceful).
    3. Deep-merge the override into the default (override wins on
       key collision; missing keys inherit the default).
    4. Flatten nested ``layer_a``/``layer_b``/``layer_c``/``layer_d``
       blocks into the flat field names the spec 011 ``PolicyConfig``
       surface expects.
    5. Validate via ``PolicyConfig(**merged)`` — any Pydantic
       :class:`ValidationError` is rewrapped as :class:`ValueError`
       with the offending YAML path in the message.

    Args:
        department_alias: Department alias (e.g. ``"nursing"``) or
            ``None`` to load the repo default only.

    Returns:
        Validated :class:`PolicyConfig` instance.

    Raises:
        FileNotFoundError: Repo default YAML is missing.
        ValueError: YAML is unparseable or fails Pydantic validation.
    """
    repo_root = _resolve_repo_root()
    default_path = repo_root / _REPO_DEFAULT_RELATIVE_PATH
    if not default_path.exists():
        raise FileNotFoundError(
            "repo policy default missing at "
            f"config/reuse-policy.default.yaml (resolved to {default_path}). "
            "Run `git status` to confirm the file is committed."
        )

    default_dict = _load_yaml_dict(default_path)

    merged: dict[str, Any] = deepcopy(default_dict)
    if department_alias is not None:
        override_dict = _load_department_override(department_alias)
        if override_dict:
            _deep_merge(merged, override_dict)

    flat = _flatten_nested_layers(merged)

    # Normalise layer_c_evolution_band from list → tuple for Pydantic
    if "layer_c_evolution_band" in flat and isinstance(
        flat["layer_c_evolution_band"], list
    ):
        flat["layer_c_evolution_band"] = tuple(flat["layer_c_evolution_band"])

    try:
        return PolicyConfig(**flat)
    except Exception as exc:
        raise ValueError(
            f"Invalid policy configuration after merge (default={default_path}, "
            f"department={department_alias!r}): {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    """Load a YAML file as a dict; non-dict roots → ValueError.

    Args:
        path: Absolute path to the YAML file (must exist).

    Returns:
        Parsed mapping; empty dict for an empty file.

    Raises:
        ValueError: YAML is malformed or the top-level node is not a
            mapping.
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML at {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(
            f"Policy YAML at {path} must be a mapping at the top level, "
            f"got {type(data).__name__}"
        )
    return data


def _load_department_override(
    department_alias: str,
) -> dict[str, Any] | None:
    """Return the department override dict, or ``None`` if absent.

    Tries the new spec 024 path first
    (``data/<dept>/02_analyze/reuse/policy.yaml``) then the legacy
    spec 011 path (``02_analyze/content/policy.yaml``). When the legacy
    path is used a one-line stderr deprecation warning is emitted.
    """
    data_root = _resolve_data_root()
    new_path = data_root / department_alias / _DEPT_POLICY_RELATIVE_PATH
    if new_path.exists():
        return _load_yaml_dict(new_path)

    legacy_path = data_root / department_alias / _LEGACY_POLICY_RELATIVE_PATH
    if legacy_path.exists():
        print(
            f"policy.yaml at {legacy_path} is deprecated; "
            "move to data/<dept>/02_analyze/reuse/policy.yaml "
            "(0.7.1 정식 제거)",
            file=sys.stderr,
        )
        return _load_yaml_dict(legacy_path)

    return None


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> None:
    """Recursively merge ``overlay`` into ``base`` in place.

    Nested dicts are merged key-by-key (override wins on collision);
    every other value type is replaced verbatim. Spec 024 partial
    override semantics — operators only need to set the keys they
    change.

    Args:
        base: Mutable target mapping. Modified in place.
        overlay: Source mapping whose values take precedence.
    """
    for key, value in overlay.items():
        if (
            key in base
            and isinstance(base[key], dict)
            and isinstance(value, dict)
        ):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _flatten_nested_layers(nested: dict[str, Any]) -> dict[str, Any]:
    """Translate spec 024 nested-layer YAML into flat PolicyConfig fields.

    The repo default YAML uses ``layer_a:`` / ``layer_b:`` / ... blocks
    for operator readability, while :class:`PolicyConfig` keeps the
    spec 011-era flat field names so downstream consumers do not
    thread a nested dict. Unknown nested keys propagate untouched so
    a Pydantic validation error names the offending field.

    Args:
        nested: Dict that may contain ``layer_a`` ... ``layer_d``
            sub-mappings plus top-level keys
            (``suspicion_score_weights``, ``grade_thresholds``,
            ``blend_weights``, etc.).

    Returns:
        A new flat dict suitable for ``PolicyConfig(**dict)``.
    """
    flat: dict[str, Any] = {}
    for key, value in nested.items():
        if key in _NESTED_FLATTEN_MAP and isinstance(value, dict):
            sub_map = _NESTED_FLATTEN_MAP[key]
            for sub_key, sub_value in value.items():
                flat_key = sub_map.get(sub_key)
                if flat_key is None:
                    # Unknown nested key — pass through as-is so the
                    # Pydantic validator names it in the error message.
                    flat[f"{key}_{sub_key}"] = sub_value
                else:
                    flat[flat_key] = sub_value
        else:
            flat[key] = value
    return flat
