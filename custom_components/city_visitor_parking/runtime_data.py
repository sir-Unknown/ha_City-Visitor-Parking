"""Runtime data definitions for the City visitor parking integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from pycityvisitorparking import Client
    from pycityvisitorparking.provider.base import BaseProvider

    from .coordinator import CityVisitorParkingCoordinator
    from .models import AutoEndState, OperatingTimeOverrides, ProviderConfig

    type CityVisitorParkingConfigEntry = ConfigEntry["CityVisitorParkingRuntimeData"]
else:

    class BaseProvider:
        """Fallback provider type when typing is unavailable."""

    CityVisitorParkingConfigEntry = object


@dataclass
class CityVisitorParkingRuntimeData:
    """Runtime data stored on the config entry."""

    client: Client
    provider: BaseProvider
    provider_config: ProviderConfig
    coordinator: CityVisitorParkingCoordinator
    permit_id: str
    auto_end_state: AutoEndState
    operating_time_overrides: OperatingTimeOverrides
    free_dates: str
    free_weekdays: list[str]
    # Favorite parking area IDs the coordinator fetches, to detect option changes.
    favorite_parking_areas: list[str]
    # Parking area chosen per reservation ID when this entry started the reservation,
    # for providers that never report it (their parking areas only choose the paid
    # hours). Shared with the coordinator; lost on restart, when the default applies.
    reservation_parking_areas: dict[str, str] = field(default_factory=dict)
