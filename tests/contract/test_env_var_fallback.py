"""T055 RED — Spec 024 Phase 7 / FR-030: env var rename with 0.7.1
deprecation fallback.

Spec 024 renames the YouTube channel ID env var from
``TUBE_SCOUT_CHANNEL_ID_<ALIAS>`` to
``TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>``. The 0.7.0 release ships the
new name as authoritative AND keeps the old name as a one-line stderr
warning fallback; 0.7.1 removes the fallback entirely.

The contract lives in ``tube_scout.services.env_var_compat``
(``resolve_youtube_channel_id_env``) — this file pins it down RED before
T064 lands the helper.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both env vars start cleared so each test sets exactly what it needs."""
    monkeypatch.delenv("TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING", raising=False)
    monkeypatch.delenv("TUBE_SCOUT_CHANNEL_ID_NURSING", raising=False)


@pytest.fixture(autouse=True)
def _reset_dedupe_state() -> None:
    """The helper dedupes the stderr warning across calls within one
    process. Each test starts from a clean slate so the assertion is
    deterministic regardless of execution order."""
    import importlib

    # Lazy import so the test file does not crash at collection time when
    # the module has not been created yet (RED phase).
    try:
        mod = importlib.import_module("tube_scout.services.env_var_compat")
    except ModuleNotFoundError:
        return
    # Reset the module-level dedupe set if present.
    if hasattr(mod, "_WARNED_ALIASES"):
        mod._WARNED_ALIASES.clear()


class TestNewEnvVarTakesPrecedence:
    """When both env vars are set, the new name wins and no warning fires."""

    def test_new_env_var_takes_precedence(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.env_var_compat import (
            resolve_youtube_channel_id_env,
        )

        monkeypatch.setenv(
            "TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING", "UC_NEW"
        )
        monkeypatch.setenv("TUBE_SCOUT_CHANNEL_ID_NURSING", "UC_OLD")

        value = resolve_youtube_channel_id_env("nursing")
        assert value == "UC_NEW"
        captured = capsys.readouterr()
        assert captured.err == "", (
            "new env var present → no deprecation warning expected; "
            f"got {captured.err!r}"
        )


class TestOldEnvVarFallback:
    """When only the old env var is set, it is used and emits a single
    stderr deprecation warning."""

    def test_old_env_var_used_as_fallback(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from tube_scout.services.env_var_compat import (
            resolve_youtube_channel_id_env,
        )

        monkeypatch.setenv("TUBE_SCOUT_CHANNEL_ID_NURSING", "UC_LEGACY")
        value = resolve_youtube_channel_id_env("nursing")
        assert value == "UC_LEGACY"

    def test_old_env_var_emits_stderr_warning(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.env_var_compat import (
            resolve_youtube_channel_id_env,
        )

        monkeypatch.setenv("TUBE_SCOUT_CHANNEL_ID_NURSING", "UC_LEGACY")
        resolve_youtube_channel_id_env("nursing")
        err = capsys.readouterr().err
        assert "TUBE_SCOUT_CHANNEL_ID_NURSING" in err, err
        assert "deprecated" in err, err
        assert "TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING" in err, err


class TestRemovalDocNote:
    """FR-030 — the warning explicitly cites 0.7.1 as the removal version
    so operators on 0.7.0 know how long the fallback lasts."""

    def test_doc_note_for_071_removal(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.env_var_compat import (
            resolve_youtube_channel_id_env,
        )

        monkeypatch.setenv("TUBE_SCOUT_CHANNEL_ID_NURSING", "UC_LEGACY")
        resolve_youtube_channel_id_env("nursing")
        err = capsys.readouterr().err
        assert "0.7.1" in err, err


class TestNeitherSet:
    """When neither env var is set the resolver returns None silently."""

    def test_neither_set_returns_none(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tube_scout.services.env_var_compat import (
            resolve_youtube_channel_id_env,
        )

        assert resolve_youtube_channel_id_env("nursing") is None
        assert capsys.readouterr().err == ""
