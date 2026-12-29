"""Tests for City visitor parking websocket API."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest
from freezegun import freeze_time
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util
from pycityvisitorparking.exceptions import PyCityVisitorParkingError, ValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.city_visitor_parking.const import (
    CONF_MUNICIPALITY,
    CONF_OPERATING_TIME_OVERRIDES,
    CONF_PERMIT_ID,
    CONF_PROVIDER_ID,
    DOMAIN,
    STATE_FREE,
    STATE_PAID,
)
from custom_components.city_visitor_parking.models import (
    AutoEndState,
    Balance,
    CoordinatorData,
    Favorite,
    PaidParkingStatus,
    ParkingArea,
    ProviderConfig,
    Reservation,
    TimeRange,
)
from custom_components.city_visitor_parking.runtime_data import (
    CityVisitorParkingRuntimeData,
)
from custom_components.city_visitor_parking.websocket_api import (
    _ws_get_parking_area,
    _ws_get_status,
    _ws_list_favorites,
    _ws_list_reservations,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.components.websocket_api.connection import ActiveConnection
    from homeassistant.core import HomeAssistant


class _FakeConnection:
    """Capture websocket responses for tests."""

    def __init__(self) -> None:
        """Initialize the fake connection."""
        self.errors: list[dict[str, object]] = []
        self.results: list[dict[str, object]] = []

    def send_error(self, msg_id: int, code: str, message: str) -> None:
        """Capture an error response."""
        self.errors.append({"id": msg_id, "code": code, "message": message})

    def send_result(self, msg_id: int, result: dict[str, object]) -> None:
        """Capture a success response."""
        self.results.append({"id": msg_id, "result": result})


async def test_ws_list_favorites_success(hass: HomeAssistant) -> None:
    """Websocket should return favorites for a loaded entry."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)

    provider = AsyncMock()
    provider.favorite_update_fields = ("license_plate", "name")
    provider.list_favorites.return_value = [
        {"id": "fav1", "license_plate": "AB-1234", "name": "Car"},
        {"id": "fav2", "license_plate": "EF-9012", "name": "Car"},
        {"license_plate": "CD-5678"},
        SimpleNamespace(name="Ignored"),
    ]
    entry.runtime_data = _runtime(provider, None)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    _ws_list_favorites(
        hass,
        connection,
        {"id": 1, "config_entry_id": entry.entry_id},
    )
    await hass.async_block_till_done()

    result = _first_result(raw_connection)
    assert result["favorite_update_fields"] == ["license_plate", "name"]
    assert result["favorites"] == [
        {"id": "fav1", "license_plate": "AB-1234", "name": "Car"},
        {"id": "fav2", "license_plate": "EF-9012", "name": "Car"},
        {"license_plate": "CD-5678"},
    ]


async def test_ws_list_favorites_invalid_target(hass: HomeAssistant) -> None:
    """Websocket should reject invalid targets."""
    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    _ws_list_favorites(
        hass,
        connection,
        {"id": 1, "config_entry_id": "missing"},
    )
    await hass.async_block_till_done()

    error = _first_error(raw_connection)
    assert error["code"] == "invalid_target"


@pytest.mark.parametrize(
    "command", [_ws_get_status, _ws_get_parking_area, _ws_list_reservations]
)
async def test_ws_commands_reject_an_invalid_target(
    hass: HomeAssistant,
    command: Callable[[HomeAssistant, ActiveConnection, dict[str, object]], None],
) -> None:
    """Websocket should reject invalid targets for the other commands."""
    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    command(
        hass,
        connection,
        {"id": 1, "config_entry_id": "missing", "parking_area_id": "2222"},
    )
    await hass.async_block_till_done()

    error = _first_error(raw_connection)
    assert error["code"] == "invalid_target"


async def test_ws_list_favorites_provider_error(hass: HomeAssistant) -> None:
    """Websocket should surface provider failures."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)

    provider = AsyncMock()
    provider.list_favorites.side_effect = PyCityVisitorParkingError
    entry.runtime_data = _runtime(provider, None)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    _ws_list_favorites(
        hass,
        connection,
        {"id": 1, "config_entry_id": entry.entry_id},
    )
    await hass.async_block_till_done()

    error = _first_error(raw_connection)
    assert error["code"] == "favorites_failed"


async def test_ws_get_status_current_window(hass: HomeAssistant) -> None:
    """Websocket should return current paid window details."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)

    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    window = TimeRange(
        start=now - timedelta(hours=1),
        end=now + timedelta(hours=1),
    )
    data = CoordinatorData(
        permit_id="permit",
        balances=(
            Balance(kind="time", amount=90, unit="MINUTE"),
            Balance(kind="money", amount=12.5, unit="EURO"),
        ),
        paid_hours=(window,),
        reservations=(),
        favorites=(),
        paid_parking_status=PaidParkingStatus(
            is_paid_now=True,
            next_change_time=window.end,
            windows_today=(window,),
        ),
        active_reservations=(),
    )
    entry.runtime_data = _runtime(AsyncMock(), data)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    with freeze_time(now):
        _ws_get_status(
            hass,
            connection,
            {"id": 1, "config_entry_id": entry.entry_id},
        )
        await hass.async_block_till_done()

    response = _first_result(raw_connection)
    assert response["state"] == STATE_PAID
    assert response["window_kind"] == "current"
    assert response["window_start"] == dt_util.as_local(window.start).isoformat()
    assert response["window_end"] == dt_util.as_local(window.end).isoformat()
    assert response["balances"] == [
        {"amount": 90, "unit": "MINUTE", "kind": "time", "expires_at": None},
        {"amount": 12.5, "unit": "EURO", "kind": "money", "expires_at": None},
    ]
    assert "remaining_balance" not in response
    assert "balance_unit" not in response


async def test_ws_get_status_next_window_override(hass: HomeAssistant) -> None:
    """Websocket should return next window when using overrides."""
    entry = _create_entry(
        options={
            CONF_OPERATING_TIME_OVERRIDES: {"mon": [{"start": "11:00", "end": "12:00"}]}
        }
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)

    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    data = CoordinatorData(
        permit_id="permit",
        balances=(),
        paid_hours=(),
        reservations=(),
        favorites=(),
        paid_parking_status=PaidParkingStatus(
            is_paid_now=False,
            next_change_time=None,
            windows_today=(),
        ),
        active_reservations=(),
    )
    entry.runtime_data = _runtime(AsyncMock(), data)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    with freeze_time(now):
        _ws_get_status(
            hass,
            connection,
            {"id": 1, "config_entry_id": entry.entry_id},
        )
        await hass.async_block_till_done()

    response = _first_result(raw_connection)
    assert response["state"] == STATE_FREE
    assert response["window_kind"] == "next"
    local_now = dt_util.as_local(now)
    expected_start_local = datetime.combine(
        local_now.date(), time(11, 0), tzinfo=local_now.tzinfo
    )
    expected_end_local = datetime.combine(
        local_now.date(), time(12, 0), tzinfo=local_now.tzinfo
    )
    assert response["window_start"] == expected_start_local.isoformat()
    assert response["window_end"] == expected_end_local.isoformat()


async def test_ws_get_status_failure_response(hass: HomeAssistant) -> None:
    """Websocket should return an error when status fails."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    entry.runtime_data = _runtime(AsyncMock(), None)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    _ws_get_status(
        hass,
        connection,
        {"id": 1, "config_entry_id": entry.entry_id},
    )
    await hass.async_block_till_done()

    error = _first_error(raw_connection)
    assert error["code"] == "status_failed"


async def test_ws_get_status_reports_an_unexpected_error(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A status that cannot be built is an error response, not a hanging card."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    entry.runtime_data = _runtime(AsyncMock(), _free_input_data(free_input=False))

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("plate AB-12-CD")

    monkeypatch.setattr(
        "custom_components.city_visitor_parking.websocket_api.build_status_payload",
        _fail,
    )
    raw_connection = _FakeConnection()
    _ws_get_status(
        hass,
        cast("ActiveConnection", raw_connection),
        {"id": 1, "config_entry_id": entry.entry_id},
    )
    await hass.async_block_till_done()

    assert _first_error(raw_connection) == {
        "id": 1,
        "code": "status_failed",
        "message": "Could not fetch status",
    }


async def test_ws_list_reservations_reads_coordinator_data(
    hass: HomeAssistant,
) -> None:
    """Websocket should list unended reservations without a provider fetch."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)

    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    running = Reservation(
        reservation_id="running",
        start_time=now - timedelta(minutes=30),
        end_time=now + timedelta(minutes=30),
        license_plate="AB-12-CD",
    )
    upcoming = Reservation(
        reservation_id="upcoming",
        start_time=now + timedelta(hours=2),
        end_time=now + timedelta(hours=3),
    )
    ended = Reservation(
        reservation_id="ended",
        start_time=now - timedelta(hours=2),
        end_time=now - timedelta(hours=1),
    )
    data = CoordinatorData(
        permit_id="permit",
        balances=(),
        paid_hours=(),
        reservations=(running, upcoming, ended),
        favorites=(Favorite(favorite_id="fav1", license_plate="AB12CD", name="Mom"),),
        paid_parking_status=PaidParkingStatus(
            is_paid_now=False, next_change_time=None, windows_today=()
        ),
        active_reservations=(running,),
    )
    provider = AsyncMock()
    provider.reservation_update_fields = ["end_time"]
    entry.runtime_data = _runtime(provider, data)
    entry.runtime_data.coordinator.last_update_success = False

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    with freeze_time(now):
        _ws_list_reservations(
            hass,
            connection,
            {"id": 1, "config_entry_id": entry.entry_id},
        )

    result = _first_result(raw_connection)
    reservations = cast("list[dict[str, object]]", result["reservations"])
    assert [item["reservation_id"] for item in reservations] == [
        "running",
        "upcoming",
    ]
    assert reservations[0]["favorite_name"] == "Mom"
    assert (result["count"], result["active_count"], result["future_count"]) == (
        2,
        1,
        1,
    )
    assert result["reservation_update_fields"] == ["end_time"]
    assert result["stale"] is True
    # The cached read must not reach the provider or refresh the coordinator.
    assert provider.mock_calls == []
    entry.runtime_data.coordinator.async_refresh.assert_not_called()


async def test_ws_list_reservations_without_data(hass: HomeAssistant) -> None:
    """Websocket should report an error before the first coordinator update."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    entry.runtime_data = _runtime(AsyncMock(), None)

    raw_connection = _FakeConnection()
    connection = cast("ActiveConnection", raw_connection)
    _ws_list_reservations(
        hass,
        connection,
        {"id": 1, "config_entry_id": entry.entry_id},
    )

    assert _first_error(raw_connection)["code"] == "reservations_failed"


def _free_input_data(*, free_input: bool) -> CoordinatorData:
    """Return coordinator data listing default parking area 19850."""
    free = PaidParkingStatus(is_paid_now=False, next_change_time=None, windows_today=())
    return CoordinatorData(
        permit_id="permit",
        balances=(),
        paid_hours=(),
        reservations=(),
        favorites=(),
        paid_parking_status=free,
        active_reservations=(),
        parking_areas=(
            ParkingArea(
                parking_area_id="19850",
                name="19850",
                paid_hours=(),
                paid_parking_status=free,
            ),
        ),
        parking_area_free_input=free_input,
    )


async def test_ws_get_parking_area_resolves_a_typed_id(hass: HomeAssistant) -> None:
    """With free input a typed ID is resolved by the provider, with its own window."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    provider = AsyncMock()
    provider.get_reservation_target.return_value = {
        "id": "2222",
        "name": "2222",
        "paid_hours": [
            {
                "start_time": (now - timedelta(hours=1)).isoformat(),
                "end_time": (now + timedelta(hours=2)).isoformat(),
            }
        ],
    }
    entry.runtime_data = _runtime(provider, _free_input_data(free_input=True))

    raw_connection = _FakeConnection()
    with freeze_time(now):
        _ws_get_parking_area(
            hass,
            cast("ActiveConnection", raw_connection),
            {"id": 1, "config_entry_id": entry.entry_id, "parking_area_id": " 2222 "},
        )
        await hass.async_block_till_done()

    provider.get_reservation_target.assert_awaited_once_with("2222")
    response = _first_result(raw_connection)
    assert response["parking_area_id"] == "2222"
    assert response["state"] == STATE_PAID
    assert (
        response["window_end"] == dt_util.as_local(now + timedelta(hours=2)).isoformat()
    )


async def test_ws_get_parking_area_rejects_unknown_ids(hass: HomeAssistant) -> None:
    """A rejected typed ID, or any unlisted ID without free input, is invalid."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    provider = AsyncMock()
    provider.get_reservation_target.side_effect = ValidationError
    raw_connection = _FakeConnection()

    for free_input in (True, False):
        entry.runtime_data = _runtime(provider, _free_input_data(free_input=free_input))
        _ws_get_parking_area(
            hass,
            cast("ActiveConnection", raw_connection),
            {"id": 1, "config_entry_id": entry.entry_id, "parking_area_id": "9999"},
        )
        await hass.async_block_till_done()

    assert [error["code"] for error in raw_connection.errors] == [
        "invalid_parking_area",
        "invalid_parking_area",
    ]
    provider.get_reservation_target.assert_awaited_once()


@pytest.mark.parametrize(
    ("result", "code"),
    [
        # A failing service is not the same as an ID that does not exist.
        ({"side_effect": PyCityVisitorParkingError}, "parking_area_failed"),
        ({"return_value": {"name": "No ID"}}, "invalid_parking_area"),
    ],
)
async def test_ws_get_parking_area_reports_a_failed_lookup(
    hass: HomeAssistant, result: dict[str, object], code: str
) -> None:
    """A typed ID that cannot be resolved returns the matching error."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    provider = AsyncMock()
    provider.get_reservation_target.configure_mock(**result)
    entry.runtime_data = _runtime(provider, _free_input_data(free_input=True))

    raw_connection = _FakeConnection()
    _ws_get_parking_area(
        hass,
        cast("ActiveConnection", raw_connection),
        {"id": 1, "config_entry_id": entry.entry_id, "parking_area_id": "2222"},
    )
    await hass.async_block_till_done()

    assert _first_error(raw_connection)["code"] == code


def _first_result(connection: _FakeConnection) -> dict[str, object]:
    """Return the first websocket result payload."""
    return cast("dict[str, object]", connection.results[0]["result"])


def _first_error(connection: _FakeConnection) -> dict[str, object]:
    """Return the first websocket error payload."""
    return cast("dict[str, object]", connection.errors[0])


def _create_entry(options: dict[str, object] | None = None) -> MockConfigEntry:
    """Create a mock entry for websocket tests."""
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
        options=options or {},
    )


async def _call_through[T](operation: Callable[[], Awaitable[T]]) -> T:
    """Run a provider call without session recovery, like a healthy coordinator."""
    return await operation()


def _runtime(
    provider: AsyncMock, data: CoordinatorData | None
) -> CityVisitorParkingRuntimeData:
    """Build runtime data for websocket tests."""
    coordinator = AsyncMock()
    coordinator.async_call_with_relogin = AsyncMock(side_effect=_call_through)
    coordinator.data = data
    return CityVisitorParkingRuntimeData(
        client=AsyncMock(),
        provider=provider,
        provider_config=ProviderConfig(
            provider_id="dvsportal",
            municipality_name="City",
            base_url=None,
            api_url=None,
        ),
        coordinator=coordinator,
        permit_id="permit",
        auto_end_state=AutoEndState(),
        operating_time_overrides={},
        free_dates="",
        free_weekdays=[],
        favorite_parking_areas=[],
    )
