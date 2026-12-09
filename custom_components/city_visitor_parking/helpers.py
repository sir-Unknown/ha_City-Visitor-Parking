"""Shared helper utilities for the City visitor parking integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast


def normalize_override_windows(value: object) -> list[dict[str, object]]:
    """Normalize override data to a list of window dicts."""
    if isinstance(value, list):
        windows = cast("list[object]", value)
        return [
            cast("dict[str, object]", window)
            for window in windows
            if isinstance(window, dict)
        ]
    if isinstance(value, dict) and "start" in value and "end" in value:
        return [cast("dict[str, object]", value)]
    return []


def normalize_plate(value: str | None) -> str:
    """Normalize a license plate for matching (uppercase alphanumeric only)."""
    if not value:
        return ""
    return "".join(ch for ch in value.strip().upper() if ch.isalnum())


def parse_comma_separated(value: str) -> list[str]:
    """Split a comma-separated string into a list of stripped, non-empty items."""
    return [x.strip() for x in value.split(",") if x.strip()]


def normalize_parking_area_ids(value: object) -> list[str]:
    """Return the stripped, non-empty parking area IDs of a list, first ones kept.

    Used for the favorite parking areas option, both on input and when reading the
    stored option, so a hand-edited or legacy value cannot break a refresh.
    """
    if not isinstance(value, list | tuple):
        return []
    parking_area_ids: list[str] = []
    for item in cast("list[object] | tuple[object, ...]", value):
        if not isinstance(item, str):
            continue
        parking_area_id = item.strip()
        if parking_area_id and parking_area_id not in parking_area_ids:
            parking_area_ids.append(parking_area_id)
    return parking_area_ids


def reservation_target_paid_hours_only(provider: object) -> bool:
    """Return whether the provider's parking areas only choose which paid hours apply.

    Such a provider does not book a reservation in a parking area, so it never
    reports one for a reservation. Library versions without the capability lack
    the attribute, which means False.
    """
    return getattr(provider, "reservation_target_paid_hours_only", False) is True


def get_attr(obj: object, name: str) -> object | None:
    """Return attribute or mapping value for name."""
    if isinstance(obj, Mapping):
        mapping = cast("Mapping[str, object]", obj)
        return mapping.get(name)
    return getattr(obj, name, None)
