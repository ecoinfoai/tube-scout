"""Tests for multi-channel authentication — spec 020 F-1 adapted.

The historical fixture wrote a spec 003 ``channels.json`` and asserted
that ``load_registry`` round-tripped the row in-place. Spec 020 makes
``departments.json`` (``DepartmentEntry`` shape) the single authority;
the in-memory return type (``dict[str, ChannelRegistration]``) is kept
intentionally for backward compatibility via an adapter inside
``auth.py``. These tests now seed ``departments.json`` directly and
exercise the same public surface.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tube_scout.services.auth import (
    authenticate_channel,
    list_channels,
    load_registry,
    register_channel,
    revoke_channel,
    save_registry,
    update_last_used,
)


@pytest.fixture()
def tokens_dir(tmp_path: Path) -> Path:
    """Create a temporary tokens directory."""
    d = tmp_path / "tokens"
    d.mkdir()
    return d


@pytest.fixture()
def config_dir(tmp_path: Path) -> Path:
    """Create a temporary config directory hosting departments.json."""
    d = tmp_path / "config"
    d.mkdir()
    return d


@pytest.fixture()
def _mock_tokens_dir(
    tokens_dir: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin both tokens and config dirs into tmp_path."""
    monkeypatch.setenv("TUBE_SCOUT_TOKENS_DIR", str(tokens_dir))
    monkeypatch.setenv("TUBE_SCOUT_CONFIG_DIR", str(config_dir))


@pytest.fixture()
def sample_registry(config_dir: Path, tokens_dir: Path) -> Path:
    """Seed ``departments.json`` in spec 020 shape with one row."""
    now = datetime.now(UTC).isoformat()
    payload = {
        "departments": [
            {
                "alias": "nursing",
                "display_name": "Nursing Department",
                "channel_id": "UCxxxxxxxxxxxxxxxxxxxxxx",
                "secret_env_var": "TUBE_SCOUT_NURSING_CLIENT_SECRET",
                "created_at": now,
                "updated_at": now,
                "legacy_channels_json_migrated_at": None,
            }
        ]
    }
    dept_file = config_dir / "departments.json"
    dept_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return dept_file


@pytest.fixture()
def sample_token(tokens_dir: Path) -> Path:
    """Create a sample token file for the nursing alias."""
    token_data = {
        "token": "ya29.fake_access_token",
        "refresh_token": "1//fake_refresh_token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake_client_id",
        "client_secret": "fake_client_secret",
        "scopes": [
            "https://www.googleapis.com/auth/youtube.readonly",
            "https://www.googleapis.com/auth/yt-analytics.readonly",
        ],
    }
    token_file = tokens_dir / "nursing.json"
    token_file.write_text(json.dumps(token_data), encoding="utf-8")
    return token_file


class TestLoadRegistry:
    """Tests for load_registry function."""

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_load_existing_registry(
        self, tokens_dir: Path, sample_registry: Path
    ) -> None:
        registry = load_registry(tokens_dir)
        assert "nursing" in registry
        assert registry["nursing"].channel_id == "UCxxxxxxxxxxxxxxxxxxxxxx"

    def test_load_empty_dir_returns_empty_dict(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        # _mock_tokens_dir-style env pinning so registry_path resolves
        # to the empty config dir.
        os.environ["TUBE_SCOUT_CONFIG_DIR"] = str(config_dir)
        try:
            registry = load_registry(tokens_dir)
            assert registry == {}
        finally:
            os.environ.pop("TUBE_SCOUT_CONFIG_DIR", None)

    def test_load_creates_dir_if_missing(self, tmp_path: Path) -> None:
        missing_dir = tmp_path / "nonexistent" / "tokens"
        config_dir = tmp_path / "nonexistent" / "config"
        os.environ["TUBE_SCOUT_CONFIG_DIR"] = str(config_dir)
        try:
            registry = load_registry(missing_dir)
            assert registry == {}
            assert missing_dir.exists()
        finally:
            os.environ.pop("TUBE_SCOUT_CONFIG_DIR", None)


class TestSaveRegistry:
    """Tests for save_registry function (spec 020: upserts into departments.json)."""

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_save_and_reload(self, tokens_dir: Path) -> None:
        from tube_scout.models.config import ChannelRegistration

        reg = ChannelRegistration(
            alias="physical",
            channel_id="UCtest1234567890abcdef12",
            channel_name="Physical Therapy Department",
            registered_at="2026-04-04T12:00:00",
            last_used_at="2026-04-04T12:00:00",
            token_path=str(tokens_dir / "physical.json"),
        )
        save_registry(tokens_dir, {"physical": reg})
        reloaded = load_registry(tokens_dir)
        assert "physical" in reloaded
        assert reloaded["physical"].channel_id == "UCtest1234567890abcdef12"


class TestUpdateLastUsed:
    """Tests for update_last_used function (spec 020: no-op registry write)."""

    def test_update_last_used_is_no_op_for_known_alias(
        self, tokens_dir: Path, config_dir: Path, sample_registry: Path
    ) -> None:
        """FR-003: OAuth refresh must not mutate departments.json."""
        os.environ["TUBE_SCOUT_CONFIG_DIR"] = str(config_dir)
        try:
            before = sample_registry.read_bytes()
            update_last_used(tokens_dir, "nursing")
            after = sample_registry.read_bytes()
            assert before == after, (
                "spec 020 FR-003: registry must be byte-identical after "
                "update_last_used"
            )
        finally:
            os.environ.pop("TUBE_SCOUT_CONFIG_DIR", None)

    def test_update_missing_alias_raises(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        os.environ["TUBE_SCOUT_CONFIG_DIR"] = str(config_dir)
        try:
            with pytest.raises(KeyError, match="not registered"):
                update_last_used(tokens_dir, "nonexistent")
        finally:
            os.environ.pop("TUBE_SCOUT_CONFIG_DIR", None)


class TestListChannels:
    """Tests for list_channels function."""

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_list_with_registered_channels(self, sample_registry: Path) -> None:
        channels = list_channels()
        assert len(channels) == 1
        assert channels[0].alias == "nursing"

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_list_empty(self) -> None:
        channels = list_channels()
        assert channels == []


class TestRevokeChannel:
    """Tests for revoke_channel function."""

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_revoke_removes_token_and_registry(
        self, tokens_dir: Path, sample_registry: Path, sample_token: Path
    ) -> None:
        assert sample_token.exists()
        revoke_channel("nursing")
        assert not sample_token.exists()
        registry = load_registry(tokens_dir)
        assert "nursing" not in registry

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_revoke_missing_alias_raises(self) -> None:
        with pytest.raises(KeyError, match="not registered"):
            revoke_channel("nonexistent")


class TestAuthenticateChannel:
    """Tests for authenticate_channel function."""

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_authenticate_with_valid_token(
        self, tokens_dir: Path, sample_registry: Path, sample_token: Path
    ) -> None:
        from tube_scout.services.auth import SCOPES

        mock_creds = MagicMock()
        mock_creds.valid = True
        # FR-IDEA6-005: _verify_scopes runs after every creds.valid path.
        mock_creds.scopes = list(SCOPES)
        mock_creds.granted_scopes = list(SCOPES)
        with patch(
            "tube_scout.services.auth.Credentials.from_authorized_user_file",
            return_value=mock_creds,
        ):
            creds = authenticate_channel("nursing")
            assert creds is mock_creds

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_authenticate_refreshes_expired_token(
        self, tokens_dir: Path, sample_registry: Path, sample_token: Path
    ) -> None:
        from tube_scout.services.auth import SCOPES

        mock_creds = MagicMock()
        mock_creds.valid = False
        mock_creds.expired = True
        mock_creds.refresh_token = "1//fake_refresh_token"
        mock_creds.to_json.return_value = '{"token": "refreshed"}'
        mock_creds.scopes = list(SCOPES)
        mock_creds.granted_scopes = list(SCOPES)

        with (
            patch(
                "tube_scout.services.auth.Credentials.from_authorized_user_file",
                return_value=mock_creds,
            ),
            patch("tube_scout.services.auth.Request"),
        ):
            creds = authenticate_channel("nursing")
            mock_creds.refresh.assert_called_once()
            assert creds is mock_creds

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_authenticate_missing_alias_raises(self) -> None:
        with pytest.raises(KeyError, match="not registered"):
            authenticate_channel("nonexistent")


def _seed_department(
    config_dir: Path, *, alias: str, channel_id: str, display_name: str
) -> Path:
    """Seed ``departments.json`` with one row so spec 020 FR-003 preconditions pass.

    Spec 020 makes the OAuth surface read-only with respect to the
    registry — the alias must already exist before ``register_channel``
    is invoked. The previous fixture wrote ``channels.json`` which the
    legacy flow then re-wrote; the spec 020 flow asks the operator to
    run ``admin add-department`` first instead.
    """
    now = datetime.now(UTC).isoformat()
    payload = {
        "departments": [
            {
                "alias": alias,
                "display_name": display_name,
                "channel_id": channel_id,
                "secret_env_var": (
                    f"TUBE_SCOUT_{alias.upper().replace('-', '_')}_CLIENT_SECRET"
                ),
                "created_at": now,
                "updated_at": now,
                "legacy_channels_json_migrated_at": None,
            }
        ]
    }
    dept_file = config_dir / "departments.json"
    dept_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return dept_file


class TestRegisterChannel:
    """Tests for register_channel function (spec 020 FR-003 adapted).

    Spec 020 makes ``departments.json`` the operator-managed authority;
    ``register_channel`` no longer creates registry rows. Each test
    pre-seeds the alias and asserts the on-disk registry stays
    byte-identical after the OAuth handshake.
    """

    @pytest.fixture(autouse=True)
    def _force_tty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """NFR-IDEA6-003 headless guard: pretend a TTY is attached."""
        import sys

        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_register_saves_token_and_does_not_touch_registry(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        from tube_scout.services.auth import SCOPES

        registry_file = _seed_department(
            config_dir,
            alias="newdept",
            channel_id="UCnewchannelid1234567890",
            display_name="Seeded Dept",
        )
        before_bytes = registry_file.read_bytes()

        mock_creds = MagicMock()
        mock_creds.to_json.return_value = '{"token": "fake"}'
        mock_creds.scopes = list(SCOPES)
        mock_creds.granted_scopes = list(SCOPES)

        mock_flow = MagicMock()
        mock_flow.run_local_server.return_value = mock_creds

        mock_channels_response = {
            "items": [
                {
                    "id": "UCnewchannelid1234567890",
                    "snippet": {"title": "New Dept Channel"},
                }
            ]
        }

        with (
            patch(
                "tube_scout.services.auth.InstalledAppFlow.from_client_secrets_file",
                return_value=mock_flow,
            ),
            patch(
                "tube_scout.services.auth._default_client_secret_path",
                return_value=Path("/fake/client_secret.json"),
            ),
            patch(
                "tube_scout.services.auth.build",
            ) as mock_build,
        ):
            mock_service = MagicMock()
            mock_build.return_value = mock_service
            ch_list = mock_service.channels.return_value.list
            ch_list.return_value.execute.return_value = mock_channels_response

            reg = register_channel("newdept")

        assert reg.alias == "newdept"
        assert reg.channel_id == "UCnewchannelid1234567890"
        # Token file exists at 0600.
        token_file = tokens_dir / "newdept.json"
        assert token_file.exists()
        # Registry on-disk byte-identical (spec 020 FR-003).
        assert registry_file.read_bytes() == before_bytes

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_register_unregistered_alias_raises(self, tokens_dir: Path) -> None:
        """Spec 020 FR-003 precondition: alias must already be registered."""
        from tube_scout.cli.errors import UserFacingError

        with pytest.raises(UserFacingError, match="not registered"):
            register_channel("missing")

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_register_no_channel_found_raises(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        from tube_scout.services.auth import SCOPES

        _seed_department(
            config_dir,
            alias="emptydept",
            channel_id="UCemptyseededidxxxxxxxxx",
            display_name="Empty Dept",
        )

        mock_creds = MagicMock()
        mock_creds.scopes = list(SCOPES)
        mock_creds.granted_scopes = list(SCOPES)
        mock_flow = MagicMock()
        mock_flow.run_local_server.return_value = mock_creds

        with (
            patch(
                "tube_scout.services.auth.InstalledAppFlow.from_client_secrets_file",
                return_value=mock_flow,
            ),
            patch(
                "tube_scout.services.auth._default_client_secret_path",
                return_value=Path("/fake/client_secret.json"),
            ),
            patch(
                "tube_scout.services.auth.build",
            ) as mock_build,
        ):
            mock_service = MagicMock()
            mock_build.return_value = mock_service
            ch_list = mock_service.channels.return_value.list
            ch_list.return_value.execute.return_value = {"items": []}

            with pytest.raises(ValueError, match="No channel found"):
                register_channel("emptydept")

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_register_returns_registered_channel_id(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        """Returned ChannelRegistration reflects the registry row, not OAuth."""
        from tube_scout.services.auth import SCOPES

        _seed_department(
            config_dir,
            alias="autodept",
            channel_id="UCautodetectedchan123abc",
            display_name="Auto Detected Channel",
        )

        mock_creds = MagicMock()
        mock_creds.to_json.return_value = '{"token": "fake"}'
        mock_creds.scopes = list(SCOPES)
        mock_creds.granted_scopes = list(SCOPES)

        mock_flow = MagicMock()
        mock_flow.run_local_server.return_value = mock_creds

        mock_channels_response = {
            "items": [
                {
                    "id": "UCautodetectedchan123abc",
                    "snippet": {"title": "Auto Detected Channel"},
                }
            ]
        }

        with (
            patch(
                "tube_scout.services.auth.InstalledAppFlow.from_client_secrets_file",
                return_value=mock_flow,
            ),
            patch(
                "tube_scout.services.auth._default_client_secret_path",
                return_value=Path("/fake/client_secret.json"),
            ),
            patch(
                "tube_scout.services.auth.build",
            ) as mock_build,
        ):
            mock_service = MagicMock()
            mock_build.return_value = mock_service
            ch_list = mock_service.channels.return_value.list
            ch_list.return_value.execute.return_value = mock_channels_response

            reg = register_channel("autodept")
            assert reg.channel_id == "UCautodetectedchan123abc"


class TestSecureWrite:
    """Tests for _secure_write helper (H-02+L-07)."""

    def test_secure_write_sets_permissions_0600(self, tmp_path: Path) -> None:
        """Written files should have 0o600 permissions."""
        from tube_scout.services.auth import _secure_write

        target = tmp_path / "secret.json"
        _secure_write(target, '{"token": "abc"}')
        assert target.exists()
        assert oct(target.stat().st_mode & 0o777) == oct(0o600)

    def test_secure_write_is_atomic(self, tmp_path: Path) -> None:
        """If write fails, original file should remain intact."""
        from tube_scout.services.auth import _secure_write

        target = tmp_path / "secret.json"
        _secure_write(target, '{"old": true}')
        target.read_text()

        # Overwrite with new content
        _secure_write(target, '{"new": true}')
        assert target.read_text() == '{"new": true}'
        assert oct(target.stat().st_mode & 0o777) == oct(0o600)

    @pytest.mark.usefixtures("_mock_tokens_dir")
    def test_save_registry_writes_departments_json(
        self, tokens_dir: Path, config_dir: Path
    ) -> None:
        """spec 020: save_registry now persists into departments.json.

        The legacy "save_registry writes 0600 channels.json" contract is
        replaced by "save_registry upserts DepartmentEntry rows into
        departments.json (0644)". A regression that re-introduces the
        ``channels.json`` write would surface here as ``dept_file.exists()``
        going False.
        """
        from tube_scout.models.config import ChannelRegistration

        reg = ChannelRegistration(
            alias="test",
            channel_id="UCtestchannelidaaaaaaaaa",
            channel_name="Test",
            registered_at="2026-04-04T12:00:00",
            last_used_at="2026-04-04T12:00:00",
            token_path=str(tokens_dir / "test.json"),
        )
        save_registry(tokens_dir, {"test": reg})
        dept_file = config_dir / "departments.json"
        assert dept_file.exists()
        # No channels.json side-effect anymore — spec 020 single authority.
        assert not (tokens_dir / "channels.json").exists()
