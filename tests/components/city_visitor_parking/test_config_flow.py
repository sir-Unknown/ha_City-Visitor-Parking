"""Tests for the City visitor parking config flow."""

from __future__ import annotations

import logging
from datetime import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Protocol
from unittest.mock import AsyncMock

import probatio as vol
import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import selector
from pycityvisitorparking.exceptions import (
    AuthError,
    ErrorCode,
    NetworkError,
    ProviderError,
    RateLimitError,
    ServiceUnavailableError,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.city_visitor_parking.config_flow import (
    CityVisitorParkingConfigFlow,
    _day_windows_key,
    _format_override_windows,
    _format_time,
    _normalize_optional_text,
    _parse_time,
    _parse_time_windows,
)
from custom_components.city_visitor_parking.const import (
    CONF_API_URL,
    CONF_BASE_URL,
    CONF_GUI_URL,
    CONF_MUNICIPALITY,
    CONF_PERMIT_ID,
    CONF_PROVIDER_ID,
    DOMAIN,
)
from custom_components.city_visitor_parking.helpers import (
    get_attr,
    normalize_override_windows,
)
from custom_components.city_visitor_parking.models import ProviderConfig

if TYPE_CHECKING:
    from types import ModuleType

    from homeassistant.config_entries import ConfigFlowResult
    from homeassistant.core import HomeAssistant
    from pytest import LogCaptureFixture, MonkeyPatch

KNOWN_MUNICIPALITY = "Apeldoorn"

LOGIN_ERRORS = [
    (AuthError, "invalid_auth"),
    (NetworkError, "cannot_connect"),
    (RateLimitError, "rate_limit"),
    (ServiceUnavailableError, "service_unavailable"),
    (ProviderError, "unknown"),
    (RuntimeError, "unknown"),
]


def _mock_provider(monkeypatch: MonkeyPatch) -> AsyncMock:
    """Return the provider the flow logs in to, with one permit."""
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1", "name": "Permit One"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )
    return provider


async def test_municipality_selector_uses_sorted_dropdown(
    hass: HomeAssistant,
) -> None:
    """Ensure the municipality field uses a sorted HA select dropdown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"

    schema = result["data_schema"].schema
    municipality_selector = schema[vol.Required(CONF_MUNICIPALITY)]
    values = _extract_option_values(municipality_selector)
    config = _extract_selector_config(municipality_selector)
    labels = _extract_option_labels(municipality_selector)

    assert isinstance(municipality_selector, selector.SelectSelector)
    assert KNOWN_MUNICIPALITY in values
    assert CONF_USERNAME in {key.schema for key in schema}
    assert CONF_PASSWORD in {key.schema for key in schema}
    assert "other" not in values
    assert config["custom_value"] is True
    assert config["mode"] == selector.SelectSelectorMode.DROPDOWN
    assert config["sort"] is True
    assert labels == sorted(labels)


async def test_config_flow_accepts_custom_municipality_label(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A typed municipality label should resolve to the matching provider."""
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1", "name": "Permit One"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: "Apeldoorn",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "create_entry"
    assert result["title"] == "Apeldoorn - PERMIT1"


@pytest.mark.parametrize(
    ("typed", "municipality"),
    [
        ("apeldoorn", "Apeldoorn"),
        # The slug of the name, and a catalog key that differs from that slug.
        ("bergen-op-zoom", "Bergen op Zoom"),
        ("doetinchem_buha", "Doetinchem (via Buha)"),
        ("Doetinchem Buha", "Doetinchem (via Buha)"),
    ],
)
async def test_config_flow_accepts_slugified_municipality_input(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, typed: str, municipality: str
) -> None:
    """A slugified municipality value should still resolve for compatibility."""
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1", "name": "Permit One"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: typed,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "create_entry"
    assert result["title"] == f"{municipality} - PERMIT1"


async def test_config_flow_rejects_unknown_custom_municipality(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """An unknown typed municipality is an error the user can correct."""
    _mock_provider(monkeypatch)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: "Not A Real Municipality",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "form"
    assert result["errors"]["base"] == "invalid_municipality"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )
    assert result["type"] == "create_entry"


async def test_config_flow_success(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Successful flow creates the entry from the initial step."""
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1", "name": "Permit One"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "create_entry"
    assert result["title"] == "Apeldoorn - PERMIT1"
    assert result["data"][CONF_PERMIT_ID] == "PERMIT1"
    assert result["data"][CONF_GUI_URL] == "https://parkeren.apeldoorn.nl/DVSPortal/"
    assert result["result"].unique_id == "dvsportal:PERMIT1:apeldoorn"


async def test_config_flow_aborts_when_the_only_permit_is_configured(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """The same permit cannot be added twice."""
    _create_entry().add_to_hass(hass)
    _mock_provider(monkeypatch)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_config_flow_asks_which_of_several_permits_to_add(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """An account with several permits offers the ones not configured yet."""
    _create_entry().add_to_hass(hass)  # PERMIT1 is already configured.
    provider = AsyncMock()
    provider.list_permits.return_value = [
        {"id": "PERMIT1", "name": "Own"},
        {"id": "PERMIT2", "name": "Shared"},
        {"id": "PERMIT3", "name": None},
    ]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "form"
    assert result["step_id"] == "permit"
    permit_selector = result["data_schema"].schema[vol.Required(CONF_PERMIT_ID)]
    assert _extract_option_values(permit_selector) == ["PERMIT2", "PERMIT3"]
    assert _extract_option_labels(permit_selector) == ["Shared (PERMIT2)", "PERMIT3"]
    # The account login does not pick a permit while adding one.
    assert provider.login.await_args.kwargs["permit_id"] is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PERMIT_ID: "PERMIT2"}
    )

    assert result["type"] == "create_entry"
    assert result["title"] == "Apeldoorn - PERMIT2"
    assert result["data"][CONF_PERMIT_ID] == "PERMIT2"
    assert result["result"].unique_id == "dvsportal:PERMIT2:apeldoorn"


async def test_config_flow_aborts_when_every_permit_is_configured(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Nothing is left to add when each permit of the account has an entry."""
    _create_entry().add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PERMIT_ID: "PERMIT2"},
        unique_id="dvsportal:PERMIT2:apeldoorn",
    ).add_to_hass(hass)
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1"}, {"id": "PERMIT2"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )

    assert result["type"] == "abort"
    assert result["reason"] == "all_permits_configured"


async def test_config_flow_invalid_auth(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    pv_library: ModuleType,
    caplog: LogCaptureFixture,
) -> None:
    """Invalid credentials should be reported."""
    provider = AsyncMock()
    provider.login.side_effect = pv_library.AuthError
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_get_versions",
        AsyncMock(return_value=("1.2.3", "4.5.6")),
    )

    with caplog.at_level(
        logging.DEBUG, logger="custom_components.city_visitor_parking.config_flow"
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
                CONF_USERNAME: "user",
                CONF_PASSWORD: "pass",
            },
        )

    assert result["type"] == "form"
    assert result["errors"]["base"] == "invalid_auth"
    assert "hacvp" in caplog.text
    assert "1.2.3" in caplog.text


@pytest.mark.parametrize(("error", "error_key"), LOGIN_ERRORS)
async def test_config_flow_recovers_from_login_errors(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    error: type[Exception],
    error_key: str,
) -> None:
    """Every login error is shown, and the same flow can still be finished."""
    provider = _mock_provider(monkeypatch)
    provider.login.side_effect = error
    user_input = {
        CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": error_key}

    provider.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] == "create_entry"
    assert result["result"].unique_id == "dvsportal:PERMIT1:apeldoorn"


async def test_config_flow_recovers_from_an_account_without_permits(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A permit without an ID cannot be used; the user can try again."""
    provider = _mock_provider(monkeypatch)
    provider.list_permits.return_value = [{"id": None, "name": "Unusable"}]
    user_input = {
        CONF_MUNICIPALITY: KNOWN_MUNICIPALITY,
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["errors"] == {"base": "no_permits"}

    provider.list_permits.return_value = [{"id": "PERMIT1"}]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] == "create_entry"


async def test_reauth_flow_success(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Reauthentication should update credentials."""
    provider = AsyncMock()
    provider.list_permits.return_value = [{"id": "PERMIT1", "name": "Permit One"}]
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new", CONF_PASSWORD: "pass"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    # Reauth logs in on the entry's permit, as the entry itself does.
    assert provider.login.await_args.kwargs["permit_id"] == "PERMIT1"


@pytest.mark.parametrize("found_at_login", [True, False])
async def test_reauth_refuses_an_account_without_the_permit(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, found_at_login: bool
) -> None:
    """Another account must not take over the entry, unless it has the permit."""
    provider = _mock_provider(monkeypatch)
    if found_at_login:
        provider.login.side_effect = ProviderError(
            "gone", error_code=ErrorCode.PERMIT_NOT_FOUND
        )
    else:
        provider.list_permits.return_value = [{"id": "OTHER"}]
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "other", CONF_PASSWORD: "pass"}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "wrong_account"}
    assert entry.data[CONF_USERNAME] == "user"

    provider.login.side_effect = None
    provider.list_permits.return_value = [{"id": "OTHER"}, {"id": "PERMIT1"}]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "other", CONF_PASSWORD: "pass"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_USERNAME] == "other"


async def test_reauth_accepts_the_same_account_when_its_permit_ended(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """An ended permit must not stop the user from saving a new password."""
    provider = _mock_provider(monkeypatch)
    provider.list_permits.return_value = [{"id": "OTHER"}]
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "changed"}
    )

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "changed"


@pytest.mark.parametrize(
    ("error", "error_key"),
    [item for item in LOGIN_ERRORS if item[0] is not AuthError],
)
async def test_reconfigure_tests_the_connection_before_saving(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    error: type[Exception],
    error_key: str,
) -> None:
    """An address that does not work is not saved, and can be corrected."""
    provider = _mock_provider(monkeypatch)
    provider.login.side_effect = error
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: "not a url", CONF_API_URL: "/api"}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": error_key}
    assert CONF_BASE_URL not in entry.data
    base_url = next(key for key in result["data_schema"].schema if key == CONF_BASE_URL)
    assert base_url.description["suggested_value"] == "not a url"

    provider.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.com", CONF_API_URL: "/api"},
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] == "https://example.com"


async def test_reconfigure_refuses_an_address_without_the_permit(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """The website of another municipality may accept the login too."""
    provider = _mock_provider(monkeypatch)
    provider.list_permits.return_value = [{"id": "OTHER"}]
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.com", CONF_API_URL: "/api"},
    )

    assert result["errors"] == {"base": "wrong_account"}
    assert CONF_BASE_URL not in entry.data

    provider.list_permits.return_value = [{"id": "PERMIT1"}]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.org", CONF_API_URL: "/api"},
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] == "https://example.org"


async def test_reconfigure_saves_the_address_when_the_login_is_refused(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """A changed address and password together must not lock the user out."""
    provider = _mock_provider(monkeypatch)
    provider.login.side_effect = AuthError
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.com", CONF_API_URL: "/api"},
    )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] == "https://example.com"


async def test_reconfigure_accepts_blank_fields_without_a_stored_address(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Some providers have no address, so the entry stores None for it."""
    _mock_provider(monkeypatch)
    entry = _create_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_BASE_URL: None, CONF_API_URL: None}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] is None


async def test_reconfigure_flow_success(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Reconfigure flow should update endpoint overrides."""
    _mock_provider(monkeypatch)
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.com", CONF_API_URL: "/api"},
    )
    await hass.async_block_till_done()

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BASE_URL] == "https://example.com"
    assert entry.data[CONF_API_URL] == "/api"


async def test_reconfigure_flow_missing_data_aborts(
    hass: HomeAssistant,
) -> None:
    """Reconfigure should abort when entry data is missing."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BASE_URL: "https://example.com", CONF_API_URL: "/api"},
    )

    assert result["type"] == "abort"
    assert result["reason"] == "unknown"


async def test_reconfigure_missing_entry_aborts(hass: HomeAssistant) -> None:
    """Reconfigure should abort when the entry is missing."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": "missing"},
    )
    assert result["type"] == "abort"
    assert result["reason"] == "unknown"


async def test_reconfigure_missing_entry_id_aborts(hass: HomeAssistant) -> None:
    """Reconfigure should abort when entry ID is missing from context."""
    flow = CityVisitorParkingConfigFlow()
    flow.hass = hass
    flow.context = {"source": "reconfigure"}

    result = await flow.async_step_reconfigure()
    assert result["type"] == "abort"
    assert result["reason"] == "unknown"


@pytest.mark.parametrize(("error", "error_key"), LOGIN_ERRORS)
async def test_reauth_flow_recovers_from_login_errors(
    hass: HomeAssistant,
    monkeypatch: MonkeyPatch,
    error: type[Exception],
    error_key: str,
) -> None:
    """Every login error is shown, and signing in again can still be finished."""
    provider = _mock_provider(monkeypatch)
    provider.login.side_effect = error

    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new", CONF_PASSWORD: "wrong"}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": error_key}
    assert entry.data[CONF_PASSWORD] == "pass"

    provider.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new", CONF_PASSWORD: "right"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_USERNAME] == "new"
    assert entry.data[CONF_PASSWORD] == "right"


def _suggested_username(result: ConfigFlowResult) -> object:
    """Return the username suggested by a rendered credential form."""
    schema = result["data_schema"]
    assert schema is not None
    key = next(k for k in schema.schema if k == CONF_USERNAME)
    return key.description["suggested_value"] if key.description else None


async def test_reauth_form_prefills_stored_username(hass: HomeAssistant) -> None:
    """The reauth form starts with the username of the entry, not the password."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )

    assert result["type"] == "form"
    assert _suggested_username(result) == "user"
    assert all(
        key.description is None
        for key in result["data_schema"].schema
        if key == CONF_PASSWORD
    )


async def test_reauth_retry_keeps_typed_username(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, pv_library: ModuleType
) -> None:
    """After a failed attempt the form shows the username that was typed."""
    provider = AsyncMock()
    provider.login.side_effect = pv_library.AuthError
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "typed", CONF_PASSWORD: "pass"}
    )

    assert result["errors"]["base"] == "invalid_auth"
    assert _suggested_username(result) == "typed"


async def test_reauth_missing_entry_aborts(hass: HomeAssistant) -> None:
    """Reauth should abort when the entry is missing."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": "missing"},
    )
    assert result["type"] == "abort"
    assert result["reason"] == "unknown"


async def test_reauth_missing_entry_id_aborts(hass: HomeAssistant) -> None:
    """Reauth should abort when entry ID is missing from context."""
    flow = CityVisitorParkingConfigFlow()
    flow.hass = hass
    flow.context = {"source": "reauth"}

    result = await flow.async_step_reauth()
    assert result["type"] == "abort"
    assert result["reason"] == "unknown"


async def test_validate_credentials_unexpected_error(
    hass: HomeAssistant, monkeypatch: MonkeyPatch, caplog: LogCaptureFixture
) -> None:
    """Unexpected errors during validation should map to unknown."""
    flow = CityVisitorParkingConfigFlow()
    flow.hass = hass
    flow._provider_config = ProviderConfig(
        provider_id="dvsportal",
        municipality_name="City",
        base_url=None,
        api_url=None,
    )

    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(side_effect=RuntimeError),
    )
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_get_versions",
        AsyncMock(return_value=("1.2.3", "4.5.6")),
    )

    errors: dict[str, str] = {}
    with caplog.at_level(
        logging.DEBUG, logger="custom_components.city_visitor_parking.config_flow"
    ):
        permits = await flow._async_validate_credentials("user", "pass", errors)

    assert permits == []
    assert errors["base"] == "unknown"
    assert "hacvp" in caplog.text
    assert "1.2.3" in caplog.text


async def test_validate_credentials_no_permits(
    hass: HomeAssistant, monkeypatch: MonkeyPatch
) -> None:
    """Credential validation should report when no permits are returned."""
    flow = CityVisitorParkingConfigFlow()
    flow.hass = hass
    flow._provider_config = ProviderConfig(
        provider_id="dvsportal",
        municipality_name="City",
        base_url=None,
        api_url=None,
    )

    provider = AsyncMock()
    provider.list_permits.return_value = []
    client = AsyncMock()
    client.get_provider.return_value = provider
    monkeypatch.setattr(
        "custom_components.city_visitor_parking.config_flow.async_create_client",
        AsyncMock(return_value=client),
    )

    errors: dict[str, str] = {}
    permits = await flow._async_validate_credentials("user", "pass", errors)

    assert permits == []
    assert errors["base"] == "no_permits"


def test_override_helper_parsing() -> None:
    """Helper parsing should validate overrides."""
    errors: dict[str, str] = {}
    assert _parse_time_windows(None, errors) == []
    assert _parse_time_windows(123, errors) == []
    assert errors["base"] == "invalid_override_format"

    errors.clear()
    assert _parse_time_windows("08:00-09:00", errors) == [
        {"start": "08:00", "end": "09:00"}
    ]
    assert _format_override_windows({"start": "09:00", "end": "10:00"}) == "09:00-10:00"
    assert _format_override_windows([{"start": "09:00"}]) == ""
    assert normalize_override_windows([]) == []
    assert _day_windows_key("mon") == "monday_paid_hours"
    assert _parse_time(time(8, 0)) == time(8, 0)
    assert _parse_time("08:00") is not None
    assert _parse_time("") is None
    assert _format_time(None) is None
    assert get_attr({"name": "test"}, "name") == "test"
    assert get_attr(SimpleNamespace(name="attr"), "name") == "attr"
    assert _normalize_optional_text(123) is None

    errors.clear()
    assert _parse_time_windows("invalid", errors) == []
    assert errors["base"] == "invalid_override_format"
    errors.clear()
    assert _parse_time_windows("aa:bb-cc:dd", errors) == []
    assert errors["base"] == "invalid_override_format"


class _SelectorConfig(Protocol):
    """Protocol for selector config objects."""

    config: dict[str, object]


def _extract_selector_config(selector: _SelectorConfig) -> dict[str, object]:
    """Return the config dict from a selector field."""
    return selector.config


def _extract_option_values(selector: dict[str, object] | _SelectorConfig) -> list[str]:
    """Return option values from a selector field."""
    option_dicts = _extract_selector_options(selector)

    values: list[str] = []
    for option in option_dicts:
        if isinstance(option, str):
            values.append(option)
            continue
        if isinstance(option, dict):
            values.append(option["value"])
        else:
            values.append(option.value)  # type: ignore[attr-defined]
    return values


def _extract_option_labels(selector: dict[str, object] | _SelectorConfig) -> list[str]:
    """Return option labels from a selector field."""
    option_dicts = _extract_selector_options(selector)

    labels: list[str] = []
    for option in option_dicts:
        if isinstance(option, str):
            labels.append(option)
            continue
        if isinstance(option, dict):
            labels.append(option["label"])
        else:
            labels.append(option.label)  # type: ignore[attr-defined]
    return labels


def _extract_selector_options(
    selector: dict[str, object] | _SelectorConfig,
) -> list[object]:
    """Return the option entries from a selector field."""
    if isinstance(selector, dict):
        selector_dict = selector
        nested = selector_dict.get("selector")
        if isinstance(nested, dict):
            selector_dict = nested
        if "select" in selector_dict:
            select_section = selector_dict.get("select")
            if isinstance(select_section, dict):
                options = select_section.get("options", [])
            else:
                options = []
        else:
            options = selector_dict.get("options", [])
    else:
        options = selector.config["options"]
    return list(options)


def _create_entry() -> MockConfigEntry:
    """Create a mock entry for reauth tests."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_PROVIDER_ID: "dvsportal",
            CONF_MUNICIPALITY: "Apeldoorn",
            CONF_PERMIT_ID: "PERMIT1",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
        unique_id="dvsportal:PERMIT1:apeldoorn",
        title="Apeldoorn - PERMIT1",
    )
