"""Tests for City visitor parking setup."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest
from homeassistant import config_entries
from homeassistant.components.lovelace.const import (
    CONF_RESOURCE_TYPE_WS,
    CONF_URL,
    LOVELACE_DATA,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from pycityvisitorparking.exceptions import (
    AuthError,
    NetworkError,
    ProviderError,
    RateLimitError,
    ServiceUnavailableError,
    ValidationError,
)
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

import custom_components.city_visitor_parking as init_module
from custom_components.city_visitor_parking.config_flow import (
    CityVisitorParkingConfigFlow,
)
from custom_components.city_visitor_parking.const import (
    AUTH_RETRY_DELAYS,
    CONF_AUTO_END,
    CONF_FAVORITE_PARKING_AREAS,
    CONF_MUNICIPALITY,
    CONF_OPERATING_TIME_OVERRIDES,
    CONF_PERMIT_ID,
    CONF_PROVIDER_ID,
    DOMAIN,
    OUTAGE_ISSUE_DELAY,
)
from custom_components.city_visitor_parking.coordinator import (
    outage_issue_id,
    permit_not_found_issue_id,
)

if TYPE_CHECKING:
    from types import ModuleType

    from aiohttp import ClientSession
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant
    from pytest import LogCaptureFixture, MonkeyPatch


async def test_async_setup_entry_auth_error(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, pv_library: ModuleType
) -> None:
    """Auth errors should raise ConfigEntryAuthFailed."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    provider = AsyncMock()
    provider.login.side_effect = pv_library.AuthError
    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )

    with pytest.raises(ConfigEntryAuthFailed):
        await init_module.async_setup_entry(hass, entry)


def _refusing_provider(
    monkeypatch: MonkeyPatch, login_results: list[Exception | None]
) -> AsyncMock:
    """Return a provider whose logins end in the given results, in order."""
    provider = AsyncMock()
    provider.login.side_effect = login_results
    provider.fetch_all.return_value = ({"id": "permit", "paid_hours": []}, [], [], [])
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )
    return provider


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delay: timedelta
) -> None:
    """Move time past a retry delay and let the retry finish."""
    freezer.tick(delay + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_refused_login_recovers_by_itself(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """A login refused at startup is retried and the reauth request disappears."""
    provider = _refusing_provider(monkeypatch, [AuthError(), None])
    entry = _create_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))

    await _advance(hass, freezer, AUTH_RETRY_DELAYS[0])

    assert provider.login.await_count == len([AuthError, None])
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert not list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))


async def test_refused_login_while_running_recovers_by_itself(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """An auth failure stops polling, so a loaded entry is retried as well."""
    provider = _refusing_provider(monkeypatch, [None, AuthError(), None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    working = provider.fetch_all.return_value
    provider.fetch_all.side_effect = AuthError()
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))

    provider.fetch_all.side_effect = None
    provider.fetch_all.return_value = working
    await _advance(hass, freezer, AUTH_RETRY_DELAYS[0])

    assert entry.runtime_data.coordinator.last_update_success is True
    assert not list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))


async def test_wrong_password_is_retried_a_limited_number_of_times(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """Retries stop, also when another error that ends setup comes in between."""
    results: list[Exception | None] = [AuthError(), ValidationError("invalid")]
    results += [AuthError()] * len(AUTH_RETRY_DELAYS)
    provider = _refusing_provider(monkeypatch, results)
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for attempt, delay in enumerate(AUTH_RETRY_DELAYS, start=1):
        await _advance(hass, freezer, delay)
        assert provider.login.await_count == 1 + attempt

    await _advance(hass, freezer, timedelta(days=1))
    assert provider.login.await_count == 1 + len(AUTH_RETRY_DELAYS)
    # The user can still sign in.
    assert list(entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH}))


@pytest.mark.parametrize("action", ["disable", "remove", "reload"])
async def test_refused_login_is_not_retried_when_no_longer_needed(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    freezer: FrozenDateTimeFactory,
    action: str,
) -> None:
    """A disabled, removed or already working entry is left alone."""
    provider = _refusing_provider(monkeypatch, [AuthError(), None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    if action == "disable":
        await hass.config_entries.async_set_disabled_by(
            entry.entry_id, config_entries.ConfigEntryDisabler.USER
        )
    elif action == "remove":
        await hass.config_entries.async_remove(entry.entry_id)
    else:
        assert await hass.config_entries.async_reload(entry.entry_id)
    logins = provider.login.await_count

    await _advance(hass, freezer, AUTH_RETRY_DELAYS[0])

    assert provider.login.await_count == logins


def _outage_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    """Return the repair issue that says the service of the entry does not work."""
    return ir.async_get(hass).async_get_issue(DOMAIN, outage_issue_id(entry.entry_id))


async def test_lasting_outage_raises_an_issue_until_recovery(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """One failed update stays quiet; a lasting outage is reported, also by setup."""
    provider = _refusing_provider(monkeypatch, [None, ServiceUnavailableError(), None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    provider.fetch_all.side_effect = ServiceUnavailableError()
    await entry.runtime_data.coordinator.async_refresh()
    assert _outage_issue(hass, entry) is None

    # A restart of the entry during the outage does not restart the clock.
    freezer.tick(OUTAGE_ISSUE_DELAY)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    issue = _outage_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders == {"name": entry.title}

    provider.fetch_all.side_effect = None
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert _outage_issue(hass, entry) is None


async def test_short_outages_do_not_add_up(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """A working update in between starts the clock again."""
    provider = _refusing_provider(monkeypatch, [None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator

    for error in (ServiceUnavailableError(), None, ServiceUnavailableError()):
        provider.fetch_all.side_effect = error
        await coordinator.async_refresh()
        freezer.tick(OUTAGE_ISSUE_DELAY)

    assert _outage_issue(hass, entry) is None


@pytest.mark.parametrize("error", [ProviderError("500"), RateLimitError("429")])
async def test_temporary_login_error_at_startup_recovers_by_itself(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Setup is tried again after a failed login, without a reload by the user."""
    provider = _refusing_provider(monkeypatch, [error, None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.SETUP_RETRY

    await _advance(hass, freezer, timedelta(minutes=1))

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert provider.login.await_count == len([error, None])


async def test_invalid_settings_are_not_reported_as_outage(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, freezer: FrozenDateTimeFactory
) -> None:
    """Settings that are not accepted stop setup; the service itself works."""
    provider = _refusing_provider(monkeypatch, [ValidationError("invalid")])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await _advance(hass, freezer, OUTAGE_ISSUE_DELAY)

    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert provider.login.await_count == 1
    assert _outage_issue(hass, entry) is None


async def test_refused_login_is_not_reported_as_outage(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A refused login already asks the user to sign in again."""
    _refusing_provider(monkeypatch, [AuthError()])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert _outage_issue(hass, entry) is None


@pytest.mark.parametrize("action", ["disable", "remove"])
@pytest.mark.parametrize(
    "state",
    [
        config_entries.ConfigEntryState.LOADED,
        config_entries.ConfigEntryState.SETUP_RETRY,
    ],
)
async def test_outage_issue_disappears_with_the_entry(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    freezer: FrozenDateTimeFactory,
    state: config_entries.ConfigEntryState,
    action: str,
) -> None:
    """A disabled or removed entry leaves no issue behind, also when not loaded."""
    login_results: dict[config_entries.ConfigEntryState, list[Exception | None]] = {
        config_entries.ConfigEntryState.LOADED: [None],
        config_entries.ConfigEntryState.SETUP_RETRY: [ServiceUnavailableError()] * 2,
    }
    provider = _refusing_provider(monkeypatch, login_results[state])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if state is config_entries.ConfigEntryState.LOADED:
        provider.fetch_all.side_effect = ServiceUnavailableError()
        await entry.runtime_data.coordinator.async_refresh()
        freezer.tick(OUTAGE_ISSUE_DELAY)
        await entry.runtime_data.coordinator.async_refresh()
    elif state is config_entries.ConfigEntryState.SETUP_RETRY:
        freezer.tick(OUTAGE_ISSUE_DELAY)
        await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is state
    assert _outage_issue(hass, entry) is not None

    if action == "disable":
        await hass.config_entries.async_set_disabled_by(
            entry.entry_id, config_entries.ConfigEntryDisabler.USER
        )
    else:
        await hass.config_entries.async_remove(entry.entry_id)

    assert _outage_issue(hass, entry) is None


@pytest.mark.parametrize("at_login", [True, False], ids=["setup_retry", "loaded"])
async def test_permit_issue_disappears_when_the_entry_is_disabled(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, at_login: bool
) -> None:
    """A disabled entry leaves no repair about its permit, also when not loaded."""
    gone = ProviderError("gone", error_code="permit_not_found")
    # The coordinator signs in once more before it reports the missing permit.
    provider = _refusing_provider(monkeypatch, [gone] if at_login else [None, None])
    entry = _create_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if not at_login:
        provider.fetch_all.side_effect = gone
        await entry.runtime_data.coordinator.async_refresh()
    issues = ir.async_get(hass)
    issue_id = permit_not_found_issue_id(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, config_entries.ConfigEntryDisabler.USER
    )

    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_async_setup_entry_network_error(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, pv_library: ModuleType
) -> None:
    """Network errors should raise ConfigEntryNotReady."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    provider = AsyncMock()
    provider.login.side_effect = pv_library.NetworkError
    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )

    with pytest.raises(ConfigEntryNotReady):
        await init_module.async_setup_entry(hass, entry)


async def test_async_setup_entry_service_unavailable(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A provider outage should raise ConfigEntryNotReady so HA retries."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    provider = AsyncMock()
    provider.login.side_effect = ServiceUnavailableError
    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )

    with pytest.raises(ConfigEntryNotReady):
        await init_module.async_setup_entry(hass, entry)


async def test_async_setup_entry_validation_error(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, pv_library: ModuleType
) -> None:
    """Settings the provider does not accept should raise ConfigEntryError."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    provider = AsyncMock()
    provider.login.side_effect = pv_library.ValidationError
    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )

    with pytest.raises(ConfigEntryError):
        await init_module.async_setup_entry(hass, entry)


async def test_async_setup_entry_permit_not_found_at_login(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, pv_library: ModuleType
) -> None:
    """A permit rejected at login raises a repair and keeps retrying setup."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    provider = AsyncMock()
    provider.login.side_effect = pv_library.ProviderError(
        "gone", error_code="permit_not_found"
    )
    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )

    with pytest.raises(ConfigEntryNotReady):
        await init_module.async_setup_entry(hass, entry)
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"permit_not_found_{entry.entry_id}"
    )
    assert issue is not None
    assert issue.translation_placeholders == {"name": entry.title}


@pytest.mark.parametrize("at_login", [True, False])
@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (AuthError("refused"), "login_refused"),
        (NetworkError("no route"), "service_failed"),
        (ProviderError("gone", error_code="permit_not_found"), "permit_unavailable"),
    ],
)
async def test_setup_failure_has_a_translated_reason(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    error: Exception,
    translation_key: str,
    at_login: bool,
) -> None:
    """The entry shows a translated reason, at login and at the first update."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    provider = _refusing_provider(monkeypatch, [error if at_login else None] * 2)
    provider.fetch_all.side_effect = error

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.error_reason_translation_key == translation_key
    for language in ("en", "nl"):
        messages = await async_get_translations(
            hass, language, "exceptions", [DOMAIN], config_flow=False
        )
        assert messages[f"component.{DOMAIN}.exceptions.{translation_key}.message"]


@pytest.mark.parametrize("at_login", [True, False])
async def test_refused_login_keeps_the_error_code_in_the_log(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
    at_login: bool,
) -> None:
    """The code tells the causes of a refusal apart, so translating must not hide it."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    error = AuthError("status 429, code pv111")
    provider = _refusing_provider(monkeypatch, [error if at_login else None] * 2)
    provider.fetch_all.side_effect = error

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert any("status 429, code pv111" in message for message in warnings)


async def test_rejected_settings_have_a_translated_reason(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Settings the provider refuses are explained in the user's language."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    _refusing_provider(monkeypatch, [ValidationError("bad url")])

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "settings_rejected"


async def test_update_listener_reloads_on_override_change(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Override changes should reload the entry."""
    entry = await _setup_entry(hass, monkeypatch)

    reload_mock = AsyncMock()
    monkeypatch.setattr(hass.config_entries, "async_reload", reload_mock)

    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_OPERATING_TIME_OVERRIDES: {"mon": [{"start": "09:00", "end": "11:00"}]}
        },
    )
    await hass.async_block_till_done()

    reload_mock.assert_awaited_once_with(entry.entry_id)


async def test_update_listener_skips_reload_without_override_change(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Non-override updates should not reload the entry."""
    entry = await _setup_entry(hass, monkeypatch)

    reload_mock = AsyncMock()
    monkeypatch.setattr(hass.config_entries, "async_reload", reload_mock)

    hass.config_entries.async_update_entry(
        entry,
        options={CONF_AUTO_END: True},
    )
    await hass.async_block_till_done()

    reload_mock.assert_not_awaited()


async def test_update_listener_refreshes_on_favorite_parking_area_change(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """New favorite parking areas are fetched by a refresh, without a reload."""
    entry = await _setup_entry(hass, monkeypatch)
    provider = cast("AsyncMock", entry.runtime_data.provider)

    reload_mock = AsyncMock()
    monkeypatch.setattr(hass.config_entries, "async_reload", reload_mock)

    hass.config_entries.async_update_entry(
        entry,
        options={CONF_FAVORITE_PARKING_AREAS: ["2222"]},
    )
    await hass.async_block_till_done()

    reload_mock.assert_not_awaited()
    provider.fetch_all.assert_awaited_with(reservation_target_ids=["2222"])
    assert entry.runtime_data.favorite_parking_areas == ["2222"]


async def test_remembered_parking_area_reaches_the_coordinator_data(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A parking area recorded in the runtime data is applied by the next refresh."""
    entry = await _setup_entry(hass, monkeypatch)
    provider = cast("AsyncMock", entry.runtime_data.provider)
    provider.reservation_target_paid_hours_only = True
    provider.fetch_all.return_value = (
        {"id": "permit", "paid_hours": []},
        [
            {
                "id": "res1",
                "start_time": "2030-01-01T10:00:00+00:00",
                "end_time": "2030-01-01T11:00:00+00:00",
            }
        ],
        [],
        [{"id": "10", "name": "10"}, {"id": "10A", "name": "10A"}],
    )

    entry.runtime_data.reservation_parking_areas["res1"] = "10A"
    await entry.runtime_data.coordinator.async_refresh()

    assert entry.runtime_data.coordinator.data.reservations[0].parking_area_id == "10A"


async def test_register_frontend_assets(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Frontend assets should register once when available."""
    hass.config.components.add("frontend")
    hass.http = AsyncMock()
    await init_module._async_register_frontend(hass, "frontend")
    await init_module._async_register_frontend(hass, "frontend")

    hass.http.async_register_static_paths.assert_awaited_once()
    assert hass.data[DOMAIN]["frontend_registered"] is True


async def test_register_frontend_assets_no_http(hass: HomeAssistant) -> None:
    """Frontend assets should skip when HTTP is unavailable."""
    hass.http = None
    await init_module._async_register_frontend(hass, "frontend")

    assert "frontend_registered" not in hass.data[DOMAIN]


async def test_register_frontend_assets_missing_dist(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Frontend assets should skip when dist path is missing."""
    hass.config.components.add("frontend")
    hass.http = AsyncMock()
    original_is_dir = Path.is_dir

    def _fake_is_dir(self: Path) -> bool:
        if str(self).endswith("frontend/dist"):
            return False
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _fake_is_dir)

    await init_module._async_register_frontend(hass, "frontend")

    hass.http.async_register_static_paths.assert_not_called()
    assert "frontend_registered" not in hass.data[DOMAIN]


async def test_register_frontend_assets_missing_translations(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
) -> None:
    """Frontend assets should warn when translations are missing."""
    hass.config.components.add("frontend")
    hass.http = AsyncMock()
    original_is_dir = Path.is_dir

    def _fake_is_dir(self: Path) -> bool:
        path = str(self)
        if path.endswith("frontend/dist/translations"):
            return False
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _fake_is_dir)
    monkeypatch.setattr(
        init_module, "async_get_versions", AsyncMock(return_value=("1.2.3", "4.5.6"))
    )

    with caplog.at_level(
        logging.WARNING, logger="custom_components.city_visitor_parking"
    ):
        await init_module._async_register_frontend(hass, "frontend")

    hass.http.async_register_static_paths.assert_awaited_once()
    assert hass.data[DOMAIN]["frontend_registered"] is True
    assert "hacvp" in caplog.text
    assert "1.2.3" in caplog.text


async def test_register_lovelace_resources_non_storage(
    hass: HomeAssistant,
) -> None:
    """Lovelace resources should skip when not storage based."""
    hass.data[LOVELACE_DATA] = SimpleNamespace(resources=SimpleNamespace())
    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert hass.data[DOMAIN]["lovelace_resources_registered"] is True


async def test_register_lovelace_resources_safe_mode(hass: HomeAssistant) -> None:
    """Lovelace resources should skip in safe mode."""
    hass.config.safe_mode = True
    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert "lovelace_resources_registered" not in hass.data[DOMAIN]


async def test_register_lovelace_resources_no_data(hass: HomeAssistant) -> None:
    """Lovelace resources should skip when data is missing."""
    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert "lovelace_resources_registered" not in hass.data[DOMAIN]


async def test_register_lovelace_resources_missing_dist(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Lovelace resources should skip when dist path is missing."""

    class FakeResourceCollection:
        """Minimal resources collection for tests."""

        def __init__(self) -> None:
            self.loaded = True

        def async_items(self) -> list[dict[str, str]]:
            """Return empty items."""
            return []

    monkeypatch.setattr(
        init_module, "ResourceStorageCollection", FakeResourceCollection
    )

    resources = FakeResourceCollection()
    hass.data[LOVELACE_DATA] = SimpleNamespace(resources=resources)

    original_is_dir = Path.is_dir

    def _fake_is_dir(self: Path) -> bool:
        if str(self).endswith("frontend/dist"):
            return False
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _fake_is_dir)

    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert "lovelace_resources_registered" not in hass.data[DOMAIN]


async def test_register_lovelace_resources_updates_existing(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Lovelace resources should update existing matching entries."""

    class FakeResourceCollection:
        """Minimal resources collection for tests."""

        def __init__(self) -> None:
            self.loaded = False
            self.load_calls = 0
            self.updated: list[tuple[str, dict[str, object]]] = []
            self.created: list[dict[str, object]] = []
            self._items: list[dict[str, object]] = [
                {
                    "id": "1",
                    CONF_URL: "/city_visitor_parking/city-visitor-parking-card.js",
                    "type": "js",
                },
                {
                    "id": "2",
                    CONF_URL: None,
                    "type": "js",
                },
                {
                    "id": "3",
                    CONF_URL: "/other.js",
                    "type": "js",
                },
            ]

        async def async_load(self) -> None:
            """Track load calls."""
            self.load_calls += 1

        def async_items(self) -> list[dict[str, object]]:
            """Return the stored items."""
            return list(self._items)

        async def async_update_item(
            self, item_id: str, updates: dict[str, object]
        ) -> None:
            """Track updates."""
            self.updated.append((item_id, updates))
            for item in self._items:
                item_id_value = item.get("id")
                if isinstance(item_id_value, str) and item_id_value == item_id:
                    item.update(updates)

        async def async_create_item(self, item: dict[str, object]) -> None:
            """Track creates."""
            self.created.append(item)
            self._items.append(item)

    monkeypatch.setattr(
        init_module, "ResourceStorageCollection", FakeResourceCollection
    )

    resources = FakeResourceCollection()
    hass.data[LOVELACE_DATA] = SimpleNamespace(resources=resources)

    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert resources.load_calls == 1
    assert resources.loaded is True
    assert resources.updated
    assert resources.created == []
    assert hass.data[DOMAIN]["lovelace_resources_registered"] is True
    update = resources.updated[0][1]
    assert CONF_URL in update
    assert CONF_RESOURCE_TYPE_WS in update


async def test_register_lovelace_resources_creates_missing(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Lovelace resources should create missing expected entries."""

    class FakeResourceCollection:
        """Minimal resources collection for tests."""

        def __init__(self) -> None:
            self.loaded = False
            self.load_calls = 0
            self.updated: list[tuple[str, dict[str, object]]] = []
            self.created: list[dict[str, object]] = []
            self._items: list[dict[str, object]] = [
                {"id": "1", CONF_URL: None, "type": "js"},
                {"id": "2", CONF_URL: "/other.js", "type": "js"},
            ]

        async def async_load(self) -> None:
            """Track load calls."""
            self.load_calls += 1

        def async_items(self) -> list[dict[str, object]]:
            """Return the stored items."""
            return list(self._items)

        async def async_update_item(
            self, item_id: str, updates: dict[str, object]
        ) -> None:
            """Track updates."""
            self.updated.append((item_id, updates))
            for item in self._items:
                item_id_value = item.get("id")
                if isinstance(item_id_value, str) and item_id_value == item_id:
                    item.update(updates)

        async def async_create_item(self, item: dict[str, object]) -> None:
            """Track creates."""
            self.created.append(item)
            self._items.append(item)

    monkeypatch.setattr(
        init_module, "ResourceStorageCollection", FakeResourceCollection
    )

    resources = FakeResourceCollection()
    hass.data[LOVELACE_DATA] = SimpleNamespace(resources=resources)

    await init_module._async_register_lovelace_resources(hass, "lovelace")

    assert resources.load_calls == 1
    assert resources.loaded is True
    assert resources.updated == []
    assert resources.created
    created = resources.created[0]
    created_url = created.get(CONF_URL)
    assert isinstance(created_url, str)
    assert (
        created_url.split("?", 1)[0]
        == "/city_visitor_parking/city-visitor-parking-card.js"
    )


def test_normalize_operating_time_overrides_filters_invalid() -> None:
    """Operating time overrides should normalize valid windows only."""
    options = {
        CONF_OPERATING_TIME_OVERRIDES: {
            "mon": [
                {"start": "08:00", "end": "09:00"},
                {"start": "", "end": "10:00"},
            ],
            "tue": {"start": "10:00", "end": "11:00"},
            "fri": "bad",
            "extra": [{"start": "12:00", "end": "13:00"}],
        }
    }

    normalized = init_module._normalize_operating_time_overrides(options)

    assert normalized == {
        "mon": (("08:00", "09:00"),),
        "tue": (("10:00", "11:00"),),
    }


def _legacy_entry(version: int = 1, **overrides: object) -> MockConfigEntry:
    """Create a 1.1 entry as written before the catalog path correction."""
    data: dict[str, object] = {
        CONF_PROVIDER_ID: "dvsportal",
        CONF_MUNICIPALITY: "Venlo",
        "base_url": "https://parkeren.venlo.nl",
        "api_url": "/DVSWebAPI/api",
        CONF_PERMIT_ID: "permit",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
    }
    data.update(overrides)
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id="dvsportal:permit:venlo",
        title="Venlo - permit",
        version=version,
        minor_version=1,
    )


async def test_migrate_entry_replaces_retired_api_url(hass: HomeAssistant) -> None:
    """Entries still on the retired default path take the catalog path."""
    entry = _legacy_entry()
    entry.add_to_hass(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    assert entry.data["api_url"] == "/DVSPortal/api"
    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION


async def test_migrate_entry_drops_resolved_login_params(
    hass: HomeAssistant,
) -> None:
    """Login state the library now keeps internal is removed from the entry."""
    entry = _legacy_entry(resolved_login_params={"location": "stale"})
    entry.add_to_hass(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    assert "resolved_login_params" not in entry.data
    assert entry.data[CONF_PERMIT_ID] == "permit"
    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION


async def test_migrate_entry_keeps_custom_api_url(hass: HomeAssistant) -> None:
    """A manually chosen api_url must survive the migration."""
    entry = _legacy_entry(api_url="/custom/api")
    entry.add_to_hass(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    assert entry.data["api_url"] == "/custom/api"
    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION


async def test_migrate_entry_ignores_unknown_base_url(hass: HomeAssistant) -> None:
    """Manual ('Other') entries that are not in the catalog stay untouched."""
    entry = _legacy_entry(base_url="https://parkeren.example.org")
    entry.add_to_hass(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    assert entry.data["api_url"] == "/DVSWebAPI/api"


async def test_migrate_entry_rejects_newer_major_version(hass: HomeAssistant) -> None:
    """Entries from a newer integration version must not be migrated."""
    entry = _legacy_entry(version=CityVisitorParkingConfigFlow.VERSION + 1)
    entry.add_to_hass(hass)

    assert not await init_module.async_migrate_entry(hass, entry)


_PAID_PARKING_UNIQUE_ID = "dvsportal:permit:venlo"
_LEGACY_SENSOR_KEYS = {
    "permit_zone_availability": "paid_parking",
    "provider_chargeable_start": "provider_paid_parking_start",
    "provider_chargeable_end": "provider_paid_parking_end",
    "next_chargeable_start": "paid_parking_start",
    "next_chargeable_end": "paid_parking_end",
}


def _paid_parking_entry(minor_version: int) -> MockConfigEntry:
    """Create an entry with weekday overrides at the given minor version."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PROVIDER_ID: "dvsportal", CONF_PERMIT_ID: "permit"},
        options={
            CONF_AUTO_END: True,
            CONF_OPERATING_TIME_OVERRIDES: {
                "mon": [{"start": "08:00", "end": "09:00"}]
            },
        },
        unique_id=_PAID_PARKING_UNIQUE_ID,
        title="Venlo - permit",
        version=1,
        minor_version=minor_version,
    )


def _register_sensors(
    hass: HomeAssistant, entry: MockConfigEntry, keys: list[str]
) -> dict[str, str]:
    """Register one sensor per key and return the entity ID by key."""
    registry = er.async_get(hass)
    return {
        key: registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{_PAID_PARKING_UNIQUE_ID}:{key}",
            config_entry=entry,
            suggested_object_id=f"permit_{key}",
        ).entity_id
        for key in keys
    }


async def test_migrate_entry_renames_sensor_unique_ids(hass: HomeAssistant) -> None:
    """Legacy sensor unique IDs get the paid parking keys; entity IDs stay."""
    entry = _paid_parking_entry(minor_version=3)
    entry.add_to_hass(hass)
    other = _paid_parking_entry(minor_version=3)
    other.add_to_hass(hass)
    entity_ids = _register_sensors(hass, entry, [*_LEGACY_SENSOR_KEYS, "balance"])
    registry = er.async_get(hass)
    # Another entry's sensors are not this entry's to rewrite.
    foreign = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "other:permit_zone_availability",
        config_entry=other,
        suggested_object_id="foreign",
    )

    assert await init_module.async_migrate_entry(hass, entry)

    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION
    for old_key, new_key in _LEGACY_SENSOR_KEYS.items():
        migrated = registry.async_get(entity_ids[old_key])
        assert migrated is not None
        assert migrated.entity_id == entity_ids[old_key]
        assert migrated.unique_id == f"{_PAID_PARKING_UNIQUE_ID}:{new_key}"
    untouched = registry.async_get(entity_ids["balance"])
    assert untouched is not None
    assert untouched.unique_id == f"{_PAID_PARKING_UNIQUE_ID}:balance"
    assert registry.async_get(foreign.entity_id) == foreign
    # Weekday overrides are stored by weekday, so the options need no rewrite.
    assert entry.options[CONF_AUTO_END] is True
    assert entry.options[CONF_OPERATING_TIME_OVERRIDES] == {
        "mon": [{"start": "08:00", "end": "09:00"}]
    }
    # Renamed state and attribute values cannot be migrated in automations, so
    # the user is told once through a persistent repair issue.
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "paid_parking_renamed")
    assert issue is not None
    assert issue.is_persistent
    assert issue.translation_key == "paid_parking_renamed"


async def test_migrate_entry_leaves_migrated_entry_untouched(
    hass: HomeAssistant,
) -> None:
    """An entry already on the current minor version is not rewritten."""
    entry = _paid_parking_entry(
        minor_version=CityVisitorParkingConfigFlow.MINOR_VERSION
    )
    entry.add_to_hass(hass)
    entity_ids = _register_sensors(hass, entry, list(_LEGACY_SENSOR_KEYS.values()))
    legacy_ids = _register_sensors(hass, entry, ["permit_zone_availability"])
    registry = er.async_get(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    for key, entity_id in entity_ids.items():
        stored = registry.async_get(entity_id)
        assert stored is not None
        assert stored.unique_id == f"{_PAID_PARKING_UNIQUE_ID}:{key}"
    legacy = registry.async_get(legacy_ids["permit_zone_availability"])
    assert legacy is not None
    assert legacy.unique_id == f"{_PAID_PARKING_UNIQUE_ID}:permit_zone_availability"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "paid_parking_renamed") is None


async def test_migrate_entry_skips_taken_unique_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A legacy sensor whose new unique ID already exists is left as it is."""
    entry = _paid_parking_entry(minor_version=3)
    entry.add_to_hass(hass)
    entity_ids = _register_sensors(
        hass, entry, ["permit_zone_availability", "paid_parking"]
    )
    registry = er.async_get(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    legacy = registry.async_get(entity_ids["permit_zone_availability"])
    assert legacy is not None
    assert legacy.unique_id == f"{_PAID_PARKING_UNIQUE_ID}:permit_zone_availability"
    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION
    # The duplicate is reported so the user can remove the one not needed.
    assert entity_ids["permit_zone_availability"] in caplog.text
    assert entity_ids["paid_parking"] in caplog.text


async def test_migrate_entry_without_registered_sensors(hass: HomeAssistant) -> None:
    """An entry with no registry entries still reaches the current version."""
    entry = _paid_parking_entry(minor_version=3)
    entry.add_to_hass(hass)

    assert await init_module.async_migrate_entry(hass, entry)

    assert entry.minor_version == CityVisitorParkingConfigFlow.MINOR_VERSION


def _create_entry() -> MockConfigEntry:
    """Create a mock entry for setup tests."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_PROVIDER_ID: "dvsportal",
            CONF_MUNICIPALITY: "City",
            CONF_PERMIT_ID: "permit",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
        unique_id="dvsportal:permit:city",
        title="City - permit",
    )


async def _setup_entry(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> MockConfigEntry:
    """Set up a config entry with a stub provider."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS)

    provider = AsyncMock()
    provider.fetch_all.return_value = (
        {"id": "permit", "paid_hours": []},
        [],
        [],
        [],
    )

    client = AsyncMock()
    client.get_provider.return_value = provider

    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        AsyncMock(return_value=True),
    )

    await init_module.async_setup_entry(hass, entry)

    return entry


async def test_each_entry_gets_its_own_session_closed_on_unload(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Entries must not share a session (cookie jar) and must close their own."""
    sessions: list[ClientSession] = []

    async def _fake_create_client(
        _provider: object, session: ClientSession
    ) -> AsyncMock:
        sessions.append(session)
        provider = AsyncMock()
        provider.fetch_all.return_value = (
            {"id": "permit", "paid_hours": []},
            [],
            [],
            [],
        )
        client = AsyncMock()
        client.get_provider.return_value = provider
        return client

    monkeypatch.setattr(init_module, "async_create_client", _fake_create_client)

    first_entry = _create_entry()
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**first_entry.data, CONF_PERMIT_ID: "permit2"},
        unique_id="dvsportal:permit2:city",
        title="City - permit2",
    )
    for entry in (first_entry, second_entry):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    first, second = sessions
    assert first is not second
    assert first.cookie_jar is not second.cookie_jar
    assert first is not aiohttp_client.async_get_clientsession(hass)

    # A reload replaces the session; the old one must not leak.
    assert await hass.config_entries.async_reload(first_entry.entry_id)
    await hass.async_block_till_done()
    reloaded = sessions[2]
    assert first.closed
    assert not reloaded.closed
    assert not second.closed

    assert await hass.config_entries.async_unload(first_entry.entry_id)
    assert reloaded.closed
    assert not second.closed
    assert not aiohttp_client.async_get_clientsession(hass).closed


def _login_code_entry() -> MockConfigEntry:
    """Return an entry from a version that stored the login code as permit ID."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_PROVIDER_ID: "amsterdam",
            CONF_MUNICIPALITY: "Amsterdam",
            CONF_PERMIT_ID: "139681",
            CONF_USERNAME: "139681",
            CONF_PASSWORD: "pass",
        },
        unique_id="amsterdam:139681:amsterdam",
        title="Amsterdam - 139681",
    )


async def _setup_with_permits(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    entry: MockConfigEntry,
    permits: list[dict[str, str]],
) -> AsyncMock:
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS)
    provider = AsyncMock()
    provider.list_permits.return_value = permits
    provider.fetch_all.return_value = (
        {"id": permits[0]["id"], "paid_hours": []},
        [],
        [],
        [],
    )
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        init_module, "async_create_client", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", AsyncMock(return_value=True)
    )
    await init_module.async_setup_entry(hass, entry)
    return provider


async def test_login_code_used_as_permit_id_is_replaced(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """The single permit's ID replaces the login code; history and settings stay."""
    entry = _login_code_entry()
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    sensor = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "amsterdam:139681:amsterdam:remaining_time_balance",
        config_entry=entry,
        suggested_object_id="amsterdam_139681_remaining_time_balance",
    )
    # A user-chosen entity ID without the login code is left alone.
    renamed_by_user = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "amsterdam:139681:amsterdam:paid_parking",
        config_entry=entry,
        suggested_object_id="visitor_paid_parking",
    )

    await _setup_with_permits(hass, monkeypatch, entry, [{"id": "4242"}])

    assert entry.data[CONF_PERMIT_ID] == "4242"
    assert entry.unique_id == "amsterdam:4242:amsterdam"
    assert entry.title == "Amsterdam - 4242"
    moved = registry.async_get(sensor.entity_id.replace("139681", "4242"))
    assert moved is not None
    assert moved.id == sensor.id
    assert moved.unique_id == "amsterdam:4242:amsterdam:remaining_time_balance"
    kept = registry.async_get(renamed_by_user.entity_id)
    assert kept is not None
    assert kept.unique_id == "amsterdam:4242:amsterdam:paid_parking"
    assert not any(
        "139681" in item.entity_id or "139681" in item.unique_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    )
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, init_module.permit_id_replaced_issue_id(entry.entry_id)
    )
    assert issue is not None
    assert issue.translation_placeholders == {"name": "Amsterdam - 4242", "count": "1"}


async def test_login_code_kept_when_the_permit_is_ambiguous(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """With several permits the right one is unknown, so nothing changes."""
    entry = _login_code_entry()

    await _setup_with_permits(
        hass, monkeypatch, entry, [{"id": "4242"}, {"id": "5353"}]
    )

    assert entry.data[CONF_PERMIT_ID] == "139681"
    assert entry.unique_id == "amsterdam:139681:amsterdam"
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN, init_module.permit_id_replaced_issue_id(entry.entry_id)
    )


async def test_regular_permit_id_is_not_checked(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Entries whose permit ID is not the login code need no extra request."""
    provider = await _setup_with_permits(
        hass, monkeypatch, _create_entry(), [{"id": "permit"}]
    )

    provider.list_permits.assert_not_awaited()


async def test_login_code_that_is_the_permit_id_is_left_alone(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """For most providers the login code is the permit ID: setup must not touch it.

    Registering an entity under its own unique ID again raised ValueError and the
    entry no longer loaded (DVS Portal and The Hague entries).
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_PROVIDER_ID: "dvsportal",
            CONF_MUNICIPALITY: "Rijswijk",
            CONF_PERMIT_ID: "32600",
            CONF_USERNAME: "32600",
            CONF_PASSWORD: "pass",
        },
        unique_id="dvsportal:32600:rijswijk",
        title="Rijswijk - 32600",
    )
    entry.add_to_hass(hass)
    sensor = er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        "dvsportal:32600:rijswijk:active_reservations",
        config_entry=entry,
        suggested_object_id="rijswijk_32600_actieve_reserveringen",
    )

    provider = await _setup_with_permits(hass, monkeypatch, entry, [{"id": "32600"}])

    assert entry.data[CONF_PERMIT_ID] == "32600"
    assert entry.unique_id == "dvsportal:32600:rijswijk"
    assert entry.title == "Rijswijk - 32600"
    unchanged = er.async_get(hass).async_get(sensor.entity_id)
    assert unchanged is not None
    assert unchanged.unique_id == "dvsportal:32600:rijswijk:active_reservations"
    provider.list_permits.assert_not_awaited()
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN, init_module.permit_id_replaced_issue_id(entry.entry_id)
    )


async def test_login_code_replacement_skips_an_unchanged_permit_id(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Nothing changes when the provider's permit ID is the stored one."""
    entry = _login_code_entry()
    entry.add_to_hass(hass)
    sensor = er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        "amsterdam:139681:amsterdam:paid_parking",
        config_entry=entry,
        suggested_object_id="amsterdam_139681_paid_parking",
    )

    await _setup_with_permits(hass, monkeypatch, entry, [{"id": "139681"}])

    assert entry.data[CONF_PERMIT_ID] == "139681"
    unchanged = er.async_get(hass).async_get(sensor.entity_id)
    assert unchanged is not None
    assert unchanged.unique_id == "amsterdam:139681:amsterdam:paid_parking"


async def test_login_code_replacement_is_skipped_on_a_unique_id_conflict(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A conflict leaves everything as it was and setup still succeeds."""
    entry = _login_code_entry()
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    moved = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "amsterdam:139681:amsterdam:paid_parking",
        config_entry=entry,
        suggested_object_id="amsterdam_139681_paid_parking",
    )
    # Something else already owns the unique ID the sensor would move to.
    other = MockConfigEntry(domain=DOMAIN, data={}, title="Other")
    other.add_to_hass(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "amsterdam:4242:amsterdam:paid_parking",
        config_entry=other,
        suggested_object_id="other_paid_parking",
    )

    await _setup_with_permits(hass, monkeypatch, entry, [{"id": "4242"}])

    assert entry.data[CONF_PERMIT_ID] == "139681"
    assert entry.unique_id == "amsterdam:139681:amsterdam"
    still = registry.async_get(moved.entity_id)
    assert still is not None
    assert still.unique_id == "amsterdam:139681:amsterdam:paid_parking"
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN, init_module.permit_id_replaced_issue_id(entry.entry_id)
    )
