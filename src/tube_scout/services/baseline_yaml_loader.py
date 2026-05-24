"""baseline.yaml loader for spec 024 operator-curated baseline corpus.

The auto-bootstrap (spec 011 권위 — earliest 5 videos per professor,
phrases occurring in ≥3/5 → seed) is overridden by operator-curated
additions/removals stored in
``data/<dept>/02_analyze/reuse/baseline.yaml``.

This module is the typed boundary that:

* gracefully tolerates a missing file (returns an empty config),
* parses + validates the YAML against :class:`BaselineYAMLConfig`,
* supports atomic append (tmp+rename) with duplicate idempotency,
* supports remove with boolean return semantics.

All errors carry English actionable messages so operators can
self-recover. Korean docstrings/comments are intentionally avoided
in the source per CLAUDE.md §2.2.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from tube_scout.models.reuse_baseline import (
    BaselineYAMLConfig,
    ProfessorBaselineOverride,
)

# Canonical relative path under a department root, per
# contracts/baseline_yaml_schema.md.
_BASELINE_RELATIVE_PATH = Path("02_analyze") / "reuse" / "baseline.yaml"


def _baseline_path(dept_dir: Path) -> Path:
    """Return the canonical baseline.yaml path under ``dept_dir``."""
    return dept_dir / _BASELINE_RELATIVE_PATH


def load_baseline_overrides(dept_dir: Path) -> BaselineYAMLConfig:
    """Load operator-curated baseline overrides for a department.

    Args:
        dept_dir: Department root (e.g. ``data/nursing``).

    Returns:
        Parsed :class:`BaselineYAMLConfig`. Empty config when the
        file is absent (graceful — operators only need to create
        baseline.yaml when they begin curation).

    Raises:
        ValueError: YAML is malformed or fails Pydantic validation
            (includes the offending file path in the message).
    """
    path = _baseline_path(dept_dir)
    if not path.exists():
        return BaselineYAMLConfig()

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid baseline.yaml at {path}: {exc}") from exc

    if raw is None:
        return BaselineYAMLConfig()
    if not isinstance(raw, dict):
        raise ValueError(
            f"baseline.yaml at {path} must be a mapping at the top level, "
            f"got {type(raw).__name__}"
        )

    try:
        return BaselineYAMLConfig(**raw)
    except ValidationError as exc:
        raise ValueError(
            f"Invalid baseline.yaml schema at {path}: {exc}"
        ) from exc


def append_phrase(
    dept_dir: Path,
    professor_id: str,
    phrase: str,
) -> None:
    """Append ``phrase`` to a professor's ``additional_phrases``.

    Atomic write — writes the new YAML to a sibling tmp file then
    ``Path.replace`` swaps it into place so a partial write is
    never observable. Duplicate phrases are a no-op (idempotent).

    Args:
        dept_dir: Department root.
        professor_id: Spec 011 professor pool key.
        phrase: Operator-confirmed baseline phrase (normalised
            upstream by the CLI).
    """
    config = load_baseline_overrides(dept_dir)

    professors = {
        pid: ProfessorBaselineOverride(
            additional_phrases=list(entry.additional_phrases),
            removed_auto_phrases=list(entry.removed_auto_phrases),
        )
        for pid, entry in config.professors.items()
    }
    entry = professors.setdefault(
        professor_id,
        ProfessorBaselineOverride(),
    )
    if phrase in entry.additional_phrases:
        return  # idempotent — duplicate add is a no-op
    professors[professor_id] = ProfessorBaselineOverride(
        additional_phrases=[*entry.additional_phrases, phrase],
        removed_auto_phrases=list(entry.removed_auto_phrases),
    )

    _atomic_write(dept_dir, BaselineYAMLConfig(professors=professors))


def remove_phrase(
    dept_dir: Path,
    professor_id: str,
    phrase: str,
) -> bool:
    """Remove ``phrase`` from a professor's ``additional_phrases``.

    Args:
        dept_dir: Department root.
        professor_id: Spec 011 professor pool key.
        phrase: Phrase to remove.

    Returns:
        ``True`` when the phrase was present and removed, ``False``
        when the phrase (or the professor entry) was absent — the
        caller can then surface a "nothing to do" message to the
        operator without inspecting the file again.
    """
    config = load_baseline_overrides(dept_dir)

    entry = config.professors.get(professor_id)
    if entry is None or phrase not in entry.additional_phrases:
        return False

    new_phrases = [p for p in entry.additional_phrases if p != phrase]
    professors = dict(config.professors)
    professors[professor_id] = ProfessorBaselineOverride(
        additional_phrases=new_phrases,
        removed_auto_phrases=list(entry.removed_auto_phrases),
    )
    _atomic_write(dept_dir, BaselineYAMLConfig(professors=professors))
    return True


def _atomic_write(dept_dir: Path, config: BaselineYAMLConfig) -> None:
    """Serialise ``config`` to YAML and atomically replace baseline.yaml.

    The tmp file is created in the same directory as the destination
    so :meth:`Path.replace` performs an atomic rename on POSIX. On
    any exception the tmp file is unlinked so no orphan is left
    behind.
    """
    path = _baseline_path(dept_dir)
    path.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "professors": {
            pid: {
                "additional_phrases": list(entry.additional_phrases),
                "removed_auto_phrases": list(entry.removed_auto_phrases),
            }
            for pid, entry in config.professors.items()
        }
    }

    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=".baseline_", suffix=".tmp.yaml"
    )
    tmp_path = Path(tmp_name)
    try:
        with open(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                payload,
                f,
                allow_unicode=True,
                sort_keys=True,
                default_flow_style=False,
            )
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
