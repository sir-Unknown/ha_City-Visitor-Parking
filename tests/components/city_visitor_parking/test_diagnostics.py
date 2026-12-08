"""Tests for City visitor parking diagnostics."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.city_visitor_parking.const import (
    CONF_AUTO_END,
    CONF_OPERATING_TIME_OVERRIDES,
    CONF_PROVIDER_ID,
    DOMAIN,
)
from custom_components.city_visitor_parking.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.city_visitor_parking.models import (
    AutoEndState,
    Balance,
    CoordinatorData,
    Favorite,
    PaidParkingStatus,
    ProviderConfig,
    Reservation,
    TimeRange,
)
from custom_components.city_visitor_parking.runtime_data import (
    CityVisitorParkingRuntimeData,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from custom_components.city_visitor_parking.coordinator import (
        CityVisitorParkingCoordinator,
    )
else:
    CityVisitorParkingCoordinator = object

# Shaped like a login code, which older entries stored as permit ID.
_PERMIT_ID = "Z8K4M2Q7"


@pytest.mark.parametrize(
    ("library_level", "detail"),
    [(logging.WARNING, "brief"), (logging.DEBUG, "full")],
)
async def test_diagnostics_redacts_sensitive_data(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    library_level: int,
    detail: str,
) -> None:
    """Diagnostics should redact credentials and summarize runtime data.

    Older entries stored the login code as permit ID, so it never appears. With the
    library's debug logging on, the provider part holds every recent request.
    """
    caplog.set_level(library_level, logger="pycityvisitorparking")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_PROVIDER_ID: "dvsportal",
            "municipality_name": "City",
            "permit_id": _PERMIT_ID,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
        options={
            CONF_AUTO_END: True,
            CONF_OPERATING_TIME_OVERRIDES: {
                "mon": [{"start": "08:00", "end": "18:00"}]
            },
        },
    )
    entry.add_to_hass(hass)

    availability = PaidParkingStatus(
        is_paid_now=True,
        next_change_time=None,
        windows_today=(),
    )
    data = CoordinatorData(
        permit_id=_PERMIT_ID,
        balances=(
            Balance(kind="time", amount=30, unit=None),
            Balance(kind="money", amount=4.5, unit="EURO"),
        ),
        paid_hours=(
            TimeRange(
                start=datetime(2025, 1, 1, 8, 0, tzinfo=UTC),
                end=datetime(2025, 1, 1, 18, 0, tzinfo=UTC),
            ),
        ),
        reservations=(
            Reservation(
                reservation_id="res1",
                start_time=datetime(2025, 1, 1, 9, 0, tzinfo=UTC),
                end_time=datetime(2025, 1, 1, 10, 0, tzinfo=UTC),
            ),
        ),
        favorites=(Favorite(favorite_id="fav1"),),
        paid_parking_status=availability,
        active_reservations=(),
    )
    coordinator = SimpleNamespace(
        data=data,
        update_interval=timedelta(minutes=5),
        last_update_success=True,
        last_update_success_time=datetime(2025, 1, 1, 9, 0, tzinfo=UTC),
        permit_matches_entry=False,
    )
    coordinator_typed: CityVisitorParkingCoordinator = cast(
        "CityVisitorParkingCoordinator", coordinator
    )
    provider_diagnostics = {
        "provider_id": "dvsportal",
        "responses": [{"method": "GET", "path": "/api/{id}", "status": 200}],
    }
    provider = MagicMock()
    provider.diagnostics.return_value = provider_diagnostics
    entry.runtime_data = CityVisitorParkingRuntimeData(
        client=AsyncMock(),
        provider=provider,
        provider_config=ProviderConfig(
            provider_id="dvsportal",
            municipality_name="City",
            base_url=None,
            api_url=None,
        ),
        coordinator=coordinator_typed,
        permit_id=_PERMIT_ID,
        auto_end_state=AutoEndState(),
        operating_time_overrides={},
        free_dates="",
        free_weekdays=[],
        favorite_parking_areas=[],
    )

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    entry_data = cast("dict[str, object]", diagnostics["entry_data"])
    runtime = cast("dict[str, object]", diagnostics["runtime"])
    assert entry_data[CONF_USERNAME] == REDACTED
    assert entry_data[CONF_PASSWORD] == REDACTED
    assert entry_data["permit_id"] == REDACTED
    assert runtime["permit_id"] == REDACTED
    assert _PERMIT_ID not in repr(diagnostics)
    assert runtime["permit_matches_entry"] is False
    assert runtime["paid_hours_blocks"] == 1
    assert runtime["last_update_success_time"] == "2025-01-01T09:00:00+00:00"
    assert runtime["favorites"] == 1
    # Kinds and units only; amounts are not needed to troubleshoot sensors.
    assert runtime["balances"] == [
        {"kind": "time", "unit": None},
        {"kind": "money", "unit": "EURO"},
    ]
    assert diagnostics["provider"] == provider_diagnostics
    provider.diagnostics.assert_called_once_with(detail=detail)
