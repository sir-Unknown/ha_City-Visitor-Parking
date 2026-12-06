"""Tests for City visitor parking payload helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.city_visitor_parking.const import STATE_FREE, STATE_PAID
from custom_components.city_visitor_parking.models import (
    Balance,
    CoordinatorData,
    PaidParkingStatus,
    ParkingArea,
    Reservation,
    TimeRange,
)
from custom_components.city_visitor_parking.payloads import (
    build_status_payload,
    reservation_payload,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

PAID_PARKING_STATUS_RESPONSE_KEYS = {
    "state",
    "window_kind",
    "window_start",
    "window_end",
    "balances",
    "parking_areas",
}
EXPECTED_REMAINING_MINUTES = 15
EXPECTED_MONEY_BALANCE = 7.5


@pytest.fixture(autouse=True)
def _amsterdam_time_zone() -> Iterator[None]:
    """Format payload times in a time zone with an offset from UTC."""
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Amsterdam"))
    yield
    dt_util.set_default_time_zone(previous)


def _local(value: datetime) -> str:
    """Return ``value`` as payloads format it: local time with its offset."""
    return dt_util.as_local(value).isoformat()


def test_build_status_payload_includes_parking_area_status_response_contract() -> None:
    """Status payload should always include the frontend contract key set."""
    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    current_window = TimeRange(
        start=now - timedelta(minutes=30),
        end=now + timedelta(minutes=45),
    )
    data = CoordinatorData(
        permit_id="permit-1",
        balances=(
            Balance(
                kind="time",
                amount=EXPECTED_REMAINING_MINUTES,
                unit="MINUTE",
                expires_at=datetime(2025, 12, 31, 23, 0, tzinfo=UTC),
            ),
            Balance(kind="money", amount=EXPECTED_MONEY_BALANCE, unit="EURO"),
        ),
        paid_hours=(current_window,),
        reservations=(),
        favorites=(),
        paid_parking_status=PaidParkingStatus(
            is_paid_now=True,
            next_change_time=current_window.end,
            windows_today=(current_window,),
        ),
        active_reservations=(),
    )

    payload = build_status_payload(data, {}, now)

    # Keep this assertion aligned with frontend/src/types.ts:PaidParkingStatusResponse.
    assert payload.keys() >= PAID_PARKING_STATUS_RESPONSE_KEYS
    assert payload["state"] == STATE_PAID
    assert payload["window_kind"] == "current"
    # Local time with offset: 09:30 UTC is 10:30 in Amsterdam.
    assert payload["window_start"] == "2025-01-06T10:30:00+01:00"
    assert payload["window_end"] == "2025-01-06T11:45:00+01:00"
    # Every balance in permit order, with its kind so the card needs no unit map,
    # and its expiry in local time: 23:00 UTC on 31 December is midnight in Amsterdam.
    assert payload["balances"] == [
        {
            "amount": EXPECTED_REMAINING_MINUTES,
            "unit": "MINUTE",
            "kind": "time",
            "expires_at": "2026-01-01T00:00:00+01:00",
        },
        {
            "amount": EXPECTED_MONEY_BALANCE,
            "unit": "EURO",
            "kind": "money",
            "expires_at": None,
        },
    ]


def test_build_status_payload_uses_null_window_fields_when_no_window_applies() -> None:
    """Status payload should preserve explicit nulls for unavailable window data."""
    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    next_change = now + timedelta(hours=2)
    data = CoordinatorData(
        permit_id="permit-1",
        balances=(),
        paid_hours=(),
        reservations=(),
        favorites=(),
        paid_parking_status=PaidParkingStatus(
            is_paid_now=False,
            next_change_time=next_change,
            windows_today=(),
        ),
        active_reservations=(),
    )

    payload = build_status_payload(data, {}, now)

    assert payload["state"] == STATE_FREE
    assert payload["window_kind"] is None
    assert payload["window_start"] is None
    assert payload["window_end"] is None
    assert payload["balances"] == []


def test_build_status_payload_reports_each_parking_area_with_its_own_window() -> None:
    """Each parking area has its own state and window; top level is the default."""
    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    current = TimeRange(start=now - timedelta(hours=1), end=now + timedelta(hours=1))
    later = TimeRange(start=now + timedelta(hours=1), end=now + timedelta(hours=3))
    paid = PaidParkingStatus(
        is_paid_now=True, next_change_time=current.end, windows_today=(current,)
    )
    free = PaidParkingStatus(
        is_paid_now=False, next_change_time=later.start, windows_today=(later,)
    )
    data = CoordinatorData(
        permit_id="permit-1",
        balances=(Balance(kind="time", amount=15, unit=None),),
        paid_hours=(current,),
        reservations=(),
        favorites=(),
        paid_parking_status=paid,
        active_reservations=(),
        parking_areas=(
            ParkingArea(
                parking_area_id="10",
                name="10",
                paid_hours=(current,),
                paid_parking_status=paid,
            ),
            ParkingArea(
                parking_area_id="630",
                name="630",
                description="Zone 7",
                paid_hours=(later,),
                paid_parking_status=free,
            ),
        ),
    )

    payload = build_status_payload(data, {}, now)

    # Keep aligned with frontend/src/types.ts:ParkingAreaStatus.
    assert payload["state"] == STATE_PAID
    assert payload["parking_areas"] == [
        {
            "parking_area_id": "10",
            "name": "10",
            "description": None,
            "state": STATE_PAID,
            "next_change_time": _local(current.end),
            "window_kind": "current",
            "window_start": _local(current.start),
            "window_end": _local(current.end),
        },
        {
            "parking_area_id": "630",
            "name": "630",
            "description": "Zone 7",
            "state": STATE_FREE,
            "next_change_time": _local(later.start),
            "window_kind": "next",
            "window_start": _local(later.start),
            "window_end": _local(later.end),
        },
    ]


def test_reservation_payload_includes_parking_area_only_when_present() -> None:
    """Reservations carry the parking area ID and name; unknown names use the ID."""
    start = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    parking_areas = (
        ParkingArea(
            parking_area_id="630",
            name="Centrum",
            paid_hours=(),
            paid_parking_status=PaidParkingStatus(
                is_paid_now=False, next_change_time=None, windows_today=()
            ),
        ),
    )

    def _payload(parking_area_id: str | None) -> dict[str, str]:
        reservation = Reservation(
            reservation_id="res",
            start_time=start,
            end_time=start + timedelta(hours=1),
            parking_area_id=parking_area_id,
        )
        return reservation_payload(reservation, {}, parking_areas, {}, start)

    known = _payload("630")
    assert known["parking_area_id"] == "630"
    assert known["parking_area_name"] == "Centrum"

    unknown = _payload("999")
    assert unknown["parking_area_id"] == "999"
    assert unknown["parking_area_name"] == "999"

    without_parking_area = _payload(None)
    assert "parking_area_id" not in without_parking_area
    assert "parking_area_name" not in without_parking_area


def test_reservation_payload_uses_the_paid_window_of_its_own_parking_area() -> None:
    """The paid window comes from the reservation's parking area and time span."""
    now = datetime(2025, 1, 6, 10, 0, tzinfo=UTC)
    today = TimeRange(start=now - timedelta(hours=1), end=now + timedelta(hours=11))
    tomorrow = TimeRange(start=now + timedelta(hours=23), end=now + timedelta(hours=35))
    parking_areas = (
        ParkingArea(
            parking_area_id="630",
            name="630",
            paid_hours=(today, tomorrow),
            paid_parking_status=PaidParkingStatus(
                is_paid_now=True, next_change_time=today.end, windows_today=()
            ),
        ),
    )

    def _window(start: datetime, hours: int) -> tuple[str | None, str | None]:
        reservation = Reservation(
            reservation_id="res",
            start_time=start,
            end_time=start + timedelta(hours=hours),
            parking_area_id="630",
        )
        payload = reservation_payload(reservation, {}, parking_areas, {}, now)
        return payload.get("parking_area_paid_start"), payload.get(
            "parking_area_paid_end"
        )

    # Running now: the window that is paid right now.
    assert _window(now - timedelta(minutes=30), 2) == (
        _local(today.start),
        _local(today.end),
    )
    # Planned for tomorrow: tomorrow's window, not today's.
    assert _window(now + timedelta(hours=24), 2) == (
        _local(tomorrow.start),
        _local(tomorrow.end),
    )
    # Entirely in free time (tonight): no paid window applies.
    assert _window(now + timedelta(hours=12), 2) == (None, None)
