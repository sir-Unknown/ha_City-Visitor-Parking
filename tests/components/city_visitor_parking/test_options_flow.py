"""Tests for the City visitor parking options flow."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from freezegun import freeze_time
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util
from pycityvisitorparking.exceptions import ProviderError, ValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.city_visitor_parking.config_flow import (
    CityVisitorParkingOptionsFlow,
)
from custom_components.city_visitor_parking.const import (
    CONF_AUTO_END,
    CONF_DEFAULT_PARKING_AREA,
    CONF_FAVORITE_PARKING_AREAS,
    CONF_FREE_DATES,
    CONF_FREE_WEEKDAYS,
    CONF_MUNICIPALITY,
    CONF_OPERATING_TIME_OVERRIDES,
    CONF_PERMIT_ID,
    CONF_PROVIDER_ID,
    DOMAIN,
)
from custom_components.city_visitor_parking.models import (
    PaidParkingStatus,
    ParkingArea,
    TimeRange,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.core import HomeAssistant


async def test_options_flow_save_overrides(hass: HomeAssistant) -> None:
    """Options flow should store overrides and auto-end settings."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: True,
            "operating_times": {
                "monday_paid_hours": "09:00-13:00, 14:00-17:30",
            },
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_AUTO_END] is True
    overrides = result["data"][CONF_OPERATING_TIME_OVERRIDES]
    assert overrides["mon"][0]["start"] == "09:00"
    assert overrides["mon"][0]["end"] == "13:00"
    assert overrides["mon"][1]["start"] == "14:00"
    assert overrides["mon"][1]["end"] == "17:30"
    assert entry.title == "Mock Title"


@pytest.mark.parametrize("cleared_fields", [{}, {"monday_paid_hours": ""}])
async def test_options_flow_clears_saved_paid_hours(
    hass: HomeAssistant, cleared_fields: dict[str, str]
) -> None:
    """Omitted and explicitly empty inputs both remove saved overrides."""
    entry = _create_entry(
        options={
            CONF_OPERATING_TIME_OVERRIDES: {
                "mon": [{"start": "08:00", "end": "09:00"}]
            },
            CONF_FREE_WEEKDAYS: ["sat"],
            CONF_FREE_DATES: "25-12",
        }
    )
    entry.add_to_hass(hass)
    step = await hass.config_entries.options.async_init(entry.entry_id)
    form = {
        CONF_AUTO_END: False,
        "operating_times": cleared_fields,
        "free_parking_dates": {},
    }

    result = await hass.config_entries.options.async_configure(step["flow_id"], form)

    assert result["type"] == "create_entry"
    assert entry.options[CONF_OPERATING_TIME_OVERRIDES] == {}
    assert entry.options[CONF_FREE_WEEKDAYS] == []
    assert entry.options[CONF_FREE_DATES] == ""


async def test_options_flow_keeps_a_cleared_override_empty_after_an_error(
    hass: HomeAssistant,
) -> None:
    """Fixing another field must not restore a cleared paid-hours override."""
    entry = _create_entry(
        options={
            CONF_OPERATING_TIME_OVERRIDES: {"mon": [{"start": "08:00", "end": "09:00"}]}
        }
    )
    entry.add_to_hass(hass)
    step = await hass.config_entries.options.async_init(entry.entry_id)
    form = {
        CONF_AUTO_END: False,
        "operating_times": {},
        "free_parking_dates": {CONF_FREE_DATES: "31-02"},
    }
    result = await hass.config_entries.options.async_configure(step["flow_id"], form)
    assert result["errors"] == {"base": "invalid_free_date_format"}

    day_schema = result["data_schema"].schema["operating_times"].schema.schema
    monday = next(key for key in day_schema if key == "monday_paid_hours")
    assert monday.description["suggested_value"] == ""

    form["free_parking_dates"] = {CONF_FREE_DATES: "25-12"}
    result = await hass.config_entries.options.async_configure(step["flow_id"], form)
    assert result["type"] == "create_entry"
    assert entry.options[CONF_OPERATING_TIME_OVERRIDES] == {}


async def test_options_flow_invalid_range(hass: HomeAssistant) -> None:
    """Options flow should reject invalid time ranges."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {"monday_paid_hours": "18:00-08:00"},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    assert result["type"] == "form"
    assert result["errors"]["base"] == "invalid_time_range"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {"monday_paid_hours": "08:00-18:00"},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )
    assert result["type"] == "create_entry"


async def test_options_flow_incomplete_override(hass: HomeAssistant) -> None:
    """Options flow should reject incomplete overrides."""
    entry = _create_entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {"monday_paid_hours": "08:00-"},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    assert result["type"] == "form"
    assert result["errors"]["base"] == "invalid_override_format"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {"monday_paid_hours": "08:00-18:00"},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )
    assert result["type"] == "create_entry"


@pytest.mark.parametrize("free_dates", ["31-02", "31-02-2027", "Christmas"])
async def test_options_flow_keeps_a_free_weekday_after_an_invalid_date(
    hass: HomeAssistant, free_dates: str
) -> None:
    """An invalid date keeps the form open without losing the other input."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    step = await hass.config_entries.options.async_init(entry.entry_id)
    form = {
        CONF_AUTO_END: False,
        "operating_times": {"sunday_free_parking": True},
        "free_parking_dates": {CONF_FREE_DATES: free_dates},
    }

    result = await hass.config_entries.options.async_configure(step["flow_id"], form)

    assert result["errors"] == {"base": "invalid_free_date_format"}
    operating_times = result["data_schema"].schema["operating_times"]
    assert operating_times.options["collapsed"] is False
    sunday = next(
        key for key in operating_times.schema.schema if key == "sunday_free_parking"
    )
    assert sunday.description["suggested_value"] is True

    form["free_parking_dates"] = {CONF_FREE_DATES: "25-12, 18-04-2027"}
    result = await hass.config_entries.options.async_configure(step["flow_id"], form)
    assert result["type"] == "create_entry"
    assert result["data"][CONF_FREE_WEEKDAYS] == ["sun"]
    assert result["data"][CONF_FREE_DATES] == "25-12, 18-04-2027"


async def test_options_flow_non_mapping_section(hass: HomeAssistant) -> None:
    """Options flow should handle non-mapping operating_times input."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    flow = CityVisitorParkingOptionsFlow(entry)
    flow.hass = hass
    result = await flow.async_step_init(
        {
            CONF_AUTO_END: False,
            "operating_times": "invalid",
        }
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_OPERATING_TIME_OVERRIDES] == {}

    result = await flow.async_step_init(
        {
            CONF_AUTO_END: False,
            "operating_times": "invalid",
            "free_parking_dates": {CONF_FREE_DATES: "31-02"},
        }
    )
    assert result["errors"] == {"base": "invalid_free_date_format"}


async def test_options_flow_non_mapping_overrides(hass: HomeAssistant) -> None:
    """Options flow should handle invalid stored overrides."""
    entry = _create_entry(options={CONF_OPERATING_TIME_OVERRIDES: "bad"})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"


async def test_options_flow_expands_with_overrides(hass: HomeAssistant) -> None:
    """Options flow should expand when overrides exist."""
    entry = _create_entry(
        options={
            CONF_OPERATING_TIME_OVERRIDES: {"mon": [{"start": "08:00", "end": "09:00"}]}
        }
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"


async def test_options_flow_stores_the_default_parking_area(
    hass: HomeAssistant,
) -> None:
    """A permit with several parking areas offers and stores a default area."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    free = PaidParkingStatus(is_paid_now=False, next_change_time=None, windows_today=())
    parking_areas = tuple(
        ParkingArea(
            parking_area_id=parking_area_id,
            name=parking_area_id,
            paid_hours=(),
            paid_parking_status=free,
        )
        for parking_area_id in ("10", "630")
    )
    entry.runtime_data = SimpleNamespace(
        provider=SimpleNamespace(),
        coordinator=SimpleNamespace(data=SimpleNamespace(parking_areas=parking_areas)),
    )

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_DEFAULT_PARKING_AREA in result["data_schema"].schema

    form = {
        CONF_AUTO_END: False,
        CONF_DEFAULT_PARKING_AREA: "630",
        "operating_times": {},
        "free_parking_dates": {CONF_FREE_DATES: "31-02"},
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], form)

    # An error in another field keeps the chosen area selected.
    assert result["type"] == "form"
    area = next(
        key for key in result["data_schema"].schema if key == CONF_DEFAULT_PARKING_AREA
    )
    assert area.default() == "630"

    form["free_parking_dates"] = {CONF_FREE_DATES: ""}
    result = await hass.config_entries.options.async_configure(result["flow_id"], form)
    assert result["data"][CONF_DEFAULT_PARKING_AREA] == "630"


@pytest.mark.parametrize(
    ("language", "hours", "empty"),
    [
        (
            "nl",
            "ma-vr 09:00-17:00; za 22:00-24:00; zo 00:00-02:00",
            "Geen betaaltijden deze week",
        ),
        (
            "en",
            "Mon-Fri 09:00-17:00; Sat 22:00-24:00; Sun 00:00-02:00",
            "No paid hours this week",
        ),
    ],
)
async def test_options_flow_localizes_paid_hours_only_parking_areas(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    hours: str,
    empty: str,
) -> None:
    """Translate actual paid windows, leaving official names and fallback untouched."""
    hass.config.language = language
    tz = ZoneInfo("Europe/Amsterdam")
    monday = datetime(2026, 12, 7, tzinfo=tz)
    areas = [
        (
            "T10A+T10C",
            "van Hoytemastraat, Weissenbruchstraat",
            (
                *(
                    TimeRange(
                        monday + timedelta(days=day, hours=start),
                        monday + timedelta(days=day, hours=end),
                    )
                    for day in range(5)
                    for start, end in [(9, 12), (12, 17)]
                ),
                TimeRange(
                    monday + timedelta(days=5, hours=22),
                    monday + timedelta(days=6, hours=2),
                ),
            ),
        ),
        ("10", "Benoordenhout - Zone 10", ()),
        ("T10E", "Benoordenhout - Zuid", ()),
    ]
    entry = _create_entry(options={CONF_DEFAULT_PARKING_AREA: "T10A+T10C"})
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    free = PaidParkingStatus(is_paid_now=False, next_change_time=None, windows_today=())
    entry.runtime_data = SimpleNamespace(
        provider=SimpleNamespace(reservation_target_paid_hours_only=True),
        coordinator=SimpleNamespace(
            data=SimpleNamespace(
                provider_default_parking_area_id="10",
                parking_areas=tuple(
                    ParkingArea(area_id, name, paid_hours, free)
                    for area_id, name, paid_hours in areas
                ),
            ),
        ),
    )

    with monkeypatch.context() as context, freeze_time(monday):
        context.setattr(dt_util, "DEFAULT_TIME_ZONE", tz)
        result = await hass.config_entries.options.async_init(entry.entry_id)

    choices = result["data_schema"].schema[CONF_DEFAULT_PARKING_AREA].config["options"]
    assert {choice["value"]: choice["label"] for choice in choices} == {
        "10": "Benoordenhout - Zone 10",
        "T10A+T10C": f"van Hoytemastraat, Weissenbruchstraat ({hours})",
        "T10E": f"Benoordenhout - Zuid ({empty})",
    }


async def test_options_flow_keeps_the_default_area_when_areas_are_unknown(
    hass: HomeAssistant,
) -> None:
    """Saving without known parking areas must keep the stored default area."""
    entry = _create_entry(options={CONF_DEFAULT_PARKING_AREA: "630"})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_DEFAULT_PARKING_AREA not in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    assert result["data"][CONF_DEFAULT_PARKING_AREA] == "630"


async def test_options_flow_hides_favorites_without_free_input(
    hass: HomeAssistant,
) -> None:
    """A provider that only accepts listed parking areas has no favorites field."""
    entry = _create_entry(options={CONF_FAVORITE_PARKING_AREAS: ["2222"]})
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    entry.runtime_data = _runtime("list", AsyncMock())

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_FAVORITE_PARKING_AREAS not in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            "operating_times": {},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    # The stored favorites survive a save without the field.
    assert result["data"][CONF_FAVORITE_PARKING_AREAS] == ["2222"]


async def test_options_flow_stores_checked_favorite_parking_areas(
    hass: HomeAssistant,
) -> None:
    """Favorites are trimmed and deduplicated; only new, unlisted IDs are checked."""
    entry = _create_entry(options={CONF_FAVORITE_PARKING_AREAS: ["1111"]})
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    get_reservation_target = AsyncMock()
    entry.runtime_data = _runtime("free_input", get_reservation_target)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_FAVORITE_PARKING_AREAS in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_AUTO_END: False,
            CONF_FAVORITE_PARKING_AREAS: [" 2222 ", "2222", "1111", "10", ""],
            "operating_times": {},
            "free_parking_dates": {CONF_FREE_DATES: ""},
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_FAVORITE_PARKING_AREAS] == ["2222", "1111", "10"]
    # 1111 is already stored and 10 is listed for the permit.
    get_reservation_target.assert_awaited_once_with("2222")


@pytest.mark.parametrize(
    ("error", "expected_errors"),
    [
        (
            ValidationError("unknown"),
            {CONF_FAVORITE_PARKING_AREAS: "invalid_parking_area"},
        ),
        (ProviderError("status 500"), {"base": "cannot_connect"}),
    ],
)
async def test_options_flow_rejects_a_favorite_the_provider_cannot_resolve(
    hass: HomeAssistant, error: Exception, expected_errors: dict[str, str]
) -> None:
    """An unknown ID, or a failed check, keeps the form open and stores nothing."""
    entry = _create_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    get_reservation_target = AsyncMock(side_effect=error)
    entry.runtime_data = _runtime("free_input", get_reservation_target)
    form = {
        CONF_AUTO_END: False,
        CONF_FAVORITE_PARKING_AREAS: ["9999"],
        "operating_times": {},
        "free_parking_dates": {CONF_FREE_DATES: ""},
    }

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], form)

    assert result["type"] == "form"
    assert result["errors"] == expected_errors
    assert entry.options == {}

    get_reservation_target.side_effect = None
    result = await hass.config_entries.options.async_configure(result["flow_id"], form)
    assert result["type"] == "create_entry"
    assert result["data"][CONF_FAVORITE_PARKING_AREAS] == ["9999"]


def _runtime(
    reservation_target_selection: str, get_reservation_target: AsyncMock
) -> SimpleNamespace:
    """Return loaded runtime data whose permit lists parking area 10."""

    async def _call_with_relogin(operation: Callable[[], Awaitable[object]]) -> object:
        return await operation()

    free = PaidParkingStatus(is_paid_now=False, next_change_time=None, windows_today=())
    return SimpleNamespace(
        provider=SimpleNamespace(
            reservation_target_selection=reservation_target_selection,
            get_reservation_target=get_reservation_target,
        ),
        coordinator=SimpleNamespace(
            data=SimpleNamespace(
                parking_areas=(
                    ParkingArea(
                        parking_area_id="10",
                        name="10",
                        paid_hours=(),
                        paid_parking_status=free,
                    ),
                )
            ),
            async_call_with_relogin=_call_with_relogin,
        ),
    )


def _create_entry(
    title: str | None = None,
    options: dict[str, object] | None = None,
) -> MockConfigEntry:
    """Create a mock entry for options tests."""
    data = {
        CONF_PROVIDER_ID: "dvsportal",
        CONF_MUNICIPALITY: "Apeldoorn",
        CONF_PERMIT_ID: "PERMIT1",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
    }

    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        options=options or {},
        title=title or "Mock Title",
    )
