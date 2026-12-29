"""City visitor parking integration."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast

import probatio as vol
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import CONF_RESOURCE_TYPE_WS, LOVELACE_DATA
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED
from homeassistant.const import CONF_ID, CONF_TYPE, CONF_URL, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.setup import async_when_setup
from homeassistant.util import slugify
from pycityvisitorparking import AuthError
from pycityvisitorparking.exceptions import (
    PyCityVisitorParkingError,
    ValidationError,
)

from .auth import (
    async_clear_auth_retry,
    async_provider_login,
    async_schedule_auth_retry,
)
from .client import async_create_client
from .config_flow import async_load_providers, build_unique_id
from .const import (
    CONF_API_URL,
    CONF_BASE_URL,
    CONF_DEFAULT_PARKING_AREA,
    CONF_DEMO_MODE,
    CONF_FAVORITE_PARKING_AREAS,
    CONF_FREE_DATES,
    CONF_FREE_WEEKDAYS,
    CONF_GUI_URL,
    CONF_MUNICIPALITY,
    CONF_OPERATING_TIME_OVERRIDES,
    CONF_PERMIT_ID,
    CONF_PROVIDER_ID,
    DOMAIN,
    ERROR_CODE_PERMIT_NOT_FOUND,
    PLATFORMS,
    WEEKDAY_KEYS,
)
from .coordinator import (
    CityVisitorParkingCoordinator,
    async_clear_outage,
    async_create_permit_issue,
    async_report_outage,
    permit_not_found_issue_id,
)
from .helpers import get_attr, normalize_override_windows, normalize_parking_area_ids
from .models import AutoEndState, OperatingTimeOverrides, ProviderConfig
from .runtime_data import CityVisitorParkingRuntimeData
from .services import async_setup_services
from .version import async_get_versions, build_log_block
from .websocket_api import async_setup_websocket

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry, ConfigEntryChange
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.typing import ConfigType
    from pycityvisitorparking.provider.base import BaseProvider

    from .runtime_data import CityVisitorParkingConfigEntry

_LOGGER = logging.getLogger(__name__)

# Default api_url the catalog used before providers moved to the legacy path.
_LEGACY_API_URL: Final = "/DVSWebAPI/api"
# Minor config entry version that introduced the api_url migration.
_API_URL_MIGRATION_MINOR_VERSION: Final = 2
# Entry key that persisted provider-resolved login state before the library
# started keeping that state internal.
_LEGACY_RESOLVED_LOGIN_PARAMS_KEY: Final = "resolved_login_params"
# Minor config entry version that dropped the persisted login state.
_RESOLVED_PARAMS_MIGRATION_MINOR_VERSION: Final = 3
# Minor config entry version that renamed the paid parking sensor keys.
_PAID_PARKING_MIGRATION_MINOR_VERSION: Final = 4
# Sensor keys (the unique ID suffix after ``<entry.unique_id>:``) from before the
# paid parking rename, mapped to their current keys. The keys on the left are
# stored in existing entity registries: never rename them.
_LEGACY_SENSOR_KEYS: Final[Mapping[str, str]] = {
    "permit_zone_availability": "paid_parking",
    "provider_chargeable_start": "provider_paid_parking_start",
    "provider_chargeable_end": "provider_paid_parking_end",
    "next_chargeable_start": "paid_parking_start",
    "next_chargeable_end": "paid_parking_end",
}
# Repair issue that tells users about the renamed state, attribute and
# get_status values; the rename cannot be migrated for their automations.
_PAID_PARKING_RENAMED_ISSUE_ID: Final = "paid_parking_renamed"
# Repair issue (per entry) telling that a login code stored as permit ID was replaced.
_PERMIT_ID_REPLACED_ISSUE: Final = "permit_id_replaced"
# Providers whose earlier versions stored the login code as the entry's permit ID. For
# the others the login code is the permit ID, so their entries are never touched.
_LOGIN_CODE_PERMIT_ID_PROVIDERS: Final = frozenset({"amsterdam"})


def permit_id_replaced_issue_id(entry_id: str) -> str:
    """Return the repair issue id for an entry whose permit ID was replaced."""
    return f"{_PERMIT_ID_REPLACED_ISSUE}_{entry_id}"


class _ResourceStorage(Protocol):
    """Protocol for Lovelace resource storage helpers we rely on."""

    loaded: bool

    async def async_load(self) -> None:
        """Load stored resources."""
        raise NotImplementedError

    def async_items(self) -> list[dict[str, object]]:
        """Return stored resource items."""
        raise NotImplementedError

    async def async_update_item(
        self, item_id: str, updates: dict[str, object]
    ) -> dict[str, object]:
        """Update a stored resource item."""
        raise NotImplementedError

    async def async_create_item(self, data: dict[str, object]) -> dict[str, object]:
        """Create a stored resource item."""
        raise NotImplementedError


CONFIG_SCHEMA: Final = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Schema(
            {
                vol.Optional(CONF_DEMO_MODE, default=False): cv.boolean,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the City visitor parking integration."""
    domain_config = config.get(DOMAIN) or {}
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][CONF_DEMO_MODE] = domain_config.get(CONF_DEMO_MODE, False)
    ha_cvp_version, pycvp_version = await async_get_versions(hass)
    _LOGGER.debug(
        "%s",
        build_log_block(
            "City Visitor Parking starting",
            ha_cvp_version=ha_cvp_version,
            pycvp_version=pycvp_version,
        ),
    )
    await _async_register_frontend(hass, "http")
    async_when_setup(hass, "lovelace", _async_register_lovelace_resources)
    _LOGGER.debug("Setting up services and websocket API")
    await async_setup_services(hass)
    await async_setup_websocket(hass)

    @callback
    def _async_entry_changed(_change: ConfigEntryChange, entry: ConfigEntry) -> None:
        """Remove the repairs about a failing service or permit of a disabled entry.

        Home Assistant only calls async_unload_entry for a loaded entry, while
        these repairs can also come from a setup that failed.
        """
        if entry.domain == DOMAIN and entry.disabled_by:
            async_clear_outage(hass, entry)
            ir.async_delete_issue(
                hass, DOMAIN, permit_not_found_issue_id(entry.entry_id)
            )

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, _async_entry_changed)
    return True


async def async_migrate_entry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> bool:
    """Migrate config entries to the current schema."""
    if entry.version > 1:
        # Entry written by a newer integration version; cannot downgrade.
        return False

    if entry.minor_version < _API_URL_MIGRATION_MINOR_VERSION:
        # 1.1 -> 1.2: entries copy api_url from providers.yaml at creation, so
        # catalog path corrections never reach existing entries.
        providers = await async_load_providers(hass)
        hass.config_entries.async_update_entry(
            entry,
            data=_migrate_legacy_api_url(entry.data, providers.values()),
            minor_version=_API_URL_MIGRATION_MINOR_VERSION,
        )

    if entry.minor_version < _RESOLVED_PARAMS_MIGRATION_MINOR_VERSION:
        # 1.2 -> 1.3: the library keeps provider-resolved login state internal,
        # so the copy persisted on the entry is dead data.
        hass.config_entries.async_update_entry(
            entry,
            data={
                key: value
                for key, value in entry.data.items()
                if key != _LEGACY_RESOLVED_LOGIN_PARAMS_KEY
            },
            minor_version=_RESOLVED_PARAMS_MIGRATION_MINOR_VERSION,
        )

    if entry.minor_version < _PAID_PARKING_MIGRATION_MINOR_VERSION:
        # 1.3 -> 1.4: sensor keys moved from "chargeable"/"zone availability" to
        # "paid parking". Rewrite the unique IDs so entity IDs and history stay.
        await er.async_migrate_entries(
            hass, entry.entry_id, _legacy_sensor_unique_id_update(hass, entry)
        )
        hass.config_entries.async_update_entry(
            entry, minor_version=_PAID_PARKING_MIGRATION_MINOR_VERSION
        )
        # One domain-wide issue: the rename is the same for every entry. It must
        # be persistent because the migration never runs again for this entry.
        ir.async_create_issue(
            hass,
            DOMAIN,
            _PAID_PARKING_RENAMED_ISSUE_ID,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=_PAID_PARKING_RENAMED_ISSUE_ID,
        )
    return True


def _legacy_sensor_unique_id_update(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> Callable[[er.RegistryEntry], dict[str, str] | None]:
    """Return the registry callback that renames this entry's legacy sensor IDs."""
    registry = er.async_get(hass)
    prefix = f"{entry.unique_id}:"

    def _update(registry_entry: er.RegistryEntry) -> dict[str, str] | None:
        unique_id = registry_entry.unique_id
        if not unique_id.startswith(prefix):
            return None
        new_key = _LEGACY_SENSOR_KEYS.get(unique_id.removeprefix(prefix))
        if new_key is None:
            return None
        new_unique_id = f"{prefix}{new_key}"
        # Never collide with an entity that already owns the new unique ID.
        if existing := registry.async_get_entity_id(
            registry_entry.domain, registry_entry.platform, new_unique_id
        ):
            _LOGGER.warning(
                "Cannot migrate %s to the new unique ID: %s already uses it; "
                "remove the entity that is no longer needed",
                registry_entry.entity_id,
                existing,
            )
            return None
        return {"new_unique_id": new_unique_id}

    return _update


def _migrate_legacy_api_url(
    data: Mapping[str, object], catalog: Iterable[ProviderConfig]
) -> dict[str, object]:
    """Replace the retired default api_url with the catalog value for the entry.

    Only entries whose provider and base_url match a catalog entry and whose
    stored api_url is exactly the retired default are touched, so manually
    chosen paths are never overwritten.
    """
    migrated = dict(data)
    if migrated.get(CONF_API_URL) != _LEGACY_API_URL:
        return migrated

    base_url = str(migrated.get(CONF_BASE_URL) or "").rstrip("/")
    for provider in catalog:
        if (
            provider.provider_id == migrated.get(CONF_PROVIDER_ID)
            and provider.base_url is not None
            and provider.base_url.rstrip("/") == base_url
            and provider.api_url
            and provider.api_url != _LEGACY_API_URL
        ):
            _LOGGER.info(
                "Migrating api_url for %s from %s to %s",
                provider.municipality_name,
                _LEGACY_API_URL,
                provider.api_url,
            )
            migrated[CONF_API_URL] = provider.api_url
            break
    return migrated


async def async_setup_entry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> bool:
    """Set up City visitor parking from a config entry."""
    _LOGGER.debug(
        "Initializing config entry %s for provider=%s permit=%s",
        entry.title,
        entry.data.get(CONF_PROVIDER_ID),
        entry.data.get(CONF_PERMIT_ID),
    )

    provider_config = ProviderConfig(
        provider_id=entry.data[CONF_PROVIDER_ID],
        municipality_name=entry.data[CONF_MUNICIPALITY],
        base_url=entry.data.get(CONF_BASE_URL),
        api_url=entry.data.get(CONF_API_URL),
        gui_url=entry.data.get(CONF_GUI_URL),
    )
    ha_cvp_version, pycvp_version = await async_get_versions(hass)
    # Dedicated session (own cookie jar) per entry: cookie-based provider logins
    # of different accounts on the same host must not overwrite each other.
    # Home Assistant detaches (closes) it when this entry is unloaded, fails
    # setup, or HA stops; Client never closes an injected session itself.
    session = aiohttp_client.async_create_clientsession(hass)
    client = await async_create_client(provider_config, session)
    provider = await client.get_provider(
        provider_config.provider_id,
        base_url=provider_config.base_url,
        api_uri=provider_config.api_url,
        request_context=provider_config.municipality_name,
        ha_cvp_version=ha_cvp_version,
        pycvp_version=pycvp_version,
    )
    try:
        await async_provider_login(entry, provider)
    except AuthError as err:
        async_schedule_auth_retry(hass, entry)
        # The library's message goes to the log, where it names the error code that
        # tells the causes of a refusal apart. The user sees the translation.
        raise ConfigEntryAuthFailed(
            str(err), translation_domain=DOMAIN, translation_key="login_refused"
        ) from err
    except PyCityVisitorParkingError as err:
        if err.error_code == ERROR_CODE_PERMIT_NOT_FOUND:
            # A provider may reject the entry's permit at login already. Handle it
            # like a refresh that finds the permit gone: a repair, and retries, so
            # the entry recovers when the permit is active again.
            async_create_permit_issue(hass, entry)
            translation_key = "permit_unavailable"
        elif isinstance(err, ValidationError):
            # The entry's own settings are not accepted; trying again cannot help.
            raise ConfigEntryError(
                str(err), translation_domain=DOMAIN, translation_key="settings_rejected"
            ) from err
        else:
            # Any other failure may be temporary, such as an outage or too many
            # requests. Home Assistant waits longer between each new attempt.
            async_report_outage(hass, entry)
            translation_key = "service_failed"
        raise ConfigEntryNotReady(
            str(err), translation_domain=DOMAIN, translation_key=translation_key
        ) from err

    await _async_replace_login_code_permit_id(hass, entry, provider)

    auto_end_state = AutoEndState()
    coordinator = CityVisitorParkingCoordinator(
        hass,
        provider=provider,
        config_entry=entry,
        permit_id=entry.data[CONF_PERMIT_ID],
        auto_end_state=auto_end_state,
    )
    refresh_started = time.perf_counter()
    await coordinator.async_config_entry_first_refresh()
    _LOGGER.debug(
        "Initial coordinator refresh duration for %s (permit %s): %.3fs",
        entry.title,
        entry.data.get(CONF_PERMIT_ID),
        time.perf_counter() - refresh_started,
    )

    raw_free_weekdays = entry.options.get(CONF_FREE_WEEKDAYS, [])
    entry.runtime_data = CityVisitorParkingRuntimeData(
        client=client,
        provider=provider,
        provider_config=provider_config,
        coordinator=coordinator,
        permit_id=entry.data[CONF_PERMIT_ID],
        auto_end_state=auto_end_state,
        operating_time_overrides=_normalize_operating_time_overrides(entry.options),
        free_dates=str(entry.options.get(CONF_FREE_DATES, "")),
        free_weekdays=list(raw_free_weekdays)
        if isinstance(raw_free_weekdays, list)
        else [],
        favorite_parking_areas=normalize_parking_area_ids(
            entry.options.get(CONF_FAVORITE_PARKING_AREAS)
        ),
        # The same dict the coordinator applies; services record new choices in it.
        reservation_parking_areas=coordinator.reservation_parking_areas,
    )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _normalize_operating_time_overrides(
    options: Mapping[str, object],
) -> OperatingTimeOverrides:
    """Normalize operating time overrides for change detection."""
    raw_overrides = options.get(CONF_OPERATING_TIME_OVERRIDES)
    if not isinstance(raw_overrides, Mapping):
        return {}
    raw_overrides = cast("Mapping[str, object]", raw_overrides)

    normalized: OperatingTimeOverrides = {}
    for day in WEEKDAY_KEYS:
        windows = normalize_override_windows(raw_overrides.get(day))
        if not windows:
            continue
        day_windows: list[tuple[str, str]] = []
        for window in windows:
            start = window.get("start")
            end = window.get("end")
            if not start or not end:
                continue
            day_windows.append((str(start), str(end)))
        if day_windows:
            normalized[day] = tuple(day_windows)
    return normalized


async def _async_update_listener(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> None:
    """Handle config entry updates."""
    runtime: CityVisitorParkingRuntimeData = entry.runtime_data
    overrides = _normalize_operating_time_overrides(entry.options)
    free_dates = str(entry.options.get(CONF_FREE_DATES, ""))
    raw_free_weekdays = entry.options.get(CONF_FREE_WEEKDAYS, [])
    free_weekdays = (
        list(raw_free_weekdays) if isinstance(raw_free_weekdays, list) else []
    )
    overrides_changed = overrides != runtime.operating_time_overrides
    free_dates_changed = free_dates != runtime.free_dates
    free_weekdays_changed = free_weekdays != runtime.free_weekdays
    if overrides_changed or free_dates_changed or free_weekdays_changed:
        # Reload so the coordinator recomputes availability with new windows.
        await hass.config_entries.async_reload(entry.entry_id)
        return
    favorite_parking_areas = normalize_parking_area_ids(
        entry.options.get(CONF_FAVORITE_PARKING_AREAS)
    )
    favorites_changed = favorite_parking_areas != runtime.favorite_parking_areas
    runtime.favorite_parking_areas = favorite_parking_areas
    data = runtime.coordinator.data
    default_parking_area = entry.options.get(CONF_DEFAULT_PARKING_AREA)
    if favorites_changed or (
        data.parking_areas
        and data.parking_areas[0].parking_area_id != default_parking_area
    ):
        # The coordinator reads both options on every update: favorites change which
        # parking areas it fetches, the default parking area which windows the
        # permit-level state uses. A refresh applies them without reloading the entry.
        await runtime.coordinator.async_request_refresh()


async def async_unload_entry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> bool:
    """Unload a City visitor parking config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> None:
    """Remove the entry's repair issues and login retry when it is deleted."""
    async_clear_auth_retry(hass, entry)
    async_clear_outage(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, permit_not_found_issue_id(entry.entry_id))
    ir.async_delete_issue(hass, DOMAIN, permit_id_replaced_issue_id(entry.entry_id))


async def _async_replace_login_code_permit_id(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry, provider: BaseProvider
) -> None:
    """Replace a login code that an older version stored as the entry's permit ID.

    Only for providers in ``_LOGIN_CODE_PERMIT_ID_PROVIDERS``. The login code then
    showed in the entry title, the device name and entity IDs. When the account has
    exactly one permit and its ID differs from the stored one, it replaces the login
    code there. Entity unique IDs move along, so history stays; entity IDs that
    contain the login code are renamed and a repair tells the user to update
    automations. Nothing changes when the account has several permits, when the
    permit is already used by another entry or entity, or when anything is unsure:
    this must never keep the entry from loading.
    """
    old_permit_id = entry.data.get(CONF_PERMIT_ID)
    if (
        entry.data.get(CONF_PROVIDER_ID) not in _LOGIN_CODE_PERMIT_ID_PROVIDERS
        or not old_permit_id
        or old_permit_id != entry.data.get(CONF_USERNAME)
    ):
        return
    try:
        permits = await provider.list_permits()
    except PyCityVisitorParkingError as err:
        _LOGGER.debug(
            "Cannot replace the login code used as permit ID yet: %s",
            type(err).__name__,
        )
        return
    permit_ids = {
        str(permit_id) for permit in permits if (permit_id := get_attr(permit, "id"))
    }
    if len(permit_ids) != 1:
        _LOGGER.debug(
            "Not replacing the login code used as permit ID: %d permits found",
            len(permit_ids),
        )
        return
    new_permit_id = permit_ids.pop()
    if new_permit_id == old_permit_id:
        return
    municipality = str(entry.data.get(CONF_MUNICIPALITY))
    new_unique_id = build_unique_id(
        ProviderConfig(
            provider_id=entry.data[CONF_PROVIDER_ID],
            municipality_name=municipality,
            base_url=entry.data.get(CONF_BASE_URL),
            api_url=entry.data.get(CONF_API_URL),
        ),
        new_permit_id,
    )
    if any(
        other.unique_id == new_unique_id
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ):
        _LOGGER.warning(
            "Config entry %s uses the same permit as another entry; delete one of them",
            entry.entry_id,
        )
        return

    registry = er.async_get(hass)
    old_unique_prefix = f"{entry.unique_id}:"
    old_slug, new_slug = slugify(old_permit_id), slugify(new_permit_id)
    unique_id_updates: dict[str, str] = {}
    entity_id_updates: dict[str, str] = {}
    claimed_entity_ids: set[str] = set()
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    for registry_entry in entries:
        if registry_entry.unique_id.startswith(old_unique_prefix):
            key = registry_entry.unique_id.removeprefix(old_unique_prefix)
            target = f"{new_unique_id}:{key}"
            owner = registry.async_get_entity_id(
                registry_entry.domain, registry_entry.platform, target
            )
            if owner is not None and owner != registry_entry.entity_id:
                _LOGGER.warning(
                    "Not replacing the login code used as permit ID: %s "
                    "is already registered; delete the entity that is no longer needed",
                    owner,
                )
                return
            unique_id_updates[registry_entry.entity_id] = target
        domain, object_id = registry_entry.entity_id.split(".", 1)
        new_entity_id = f"{domain}.{object_id.replace(old_slug, new_slug, 1)}"
        if (
            old_slug in object_id
            and not registry.async_is_registered(new_entity_id)
            and new_entity_id not in claimed_entity_ids
        ):
            entity_id_updates[registry_entry.entity_id] = new_entity_id
            claimed_entity_ids.add(new_entity_id)
    # Every change is checked above, so applying them cannot fail halfway.
    for entity_id, target in unique_id_updates.items():
        registry.async_update_entity(entity_id, new_unique_id=target)
    for entity_id, target in entity_id_updates.items():
        registry.async_update_entity(entity_id, new_entity_id=target)
    renamed_entity_ids = len(entity_id_updates)

    old_title = f"{municipality} - {old_permit_id}"
    title = (
        f"{municipality} - {new_permit_id}" if entry.title == old_title else entry.title
    )
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_PERMIT_ID: new_permit_id},
        unique_id=new_unique_id,
        title=title,
    )
    # The device name follows the entry's permit ID when the entities are set up.
    ir.async_create_issue(
        hass,
        DOMAIN,
        permit_id_replaced_issue_id(entry.entry_id),
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=_PERMIT_ID_REPLACED_ISSUE,
        translation_placeholders={"name": title, "count": str(renamed_entity_ids)},
    )


async def _async_register_frontend(hass: HomeAssistant, _component: str) -> None:
    """Register the frontend assets once."""
    data: dict[str, object] = hass.data.setdefault(DOMAIN, {})
    if data.get("frontend_registered"):
        return
    http = getattr(hass, "http", None)
    if http is None:
        _LOGGER.debug("HTTP component is not available")
        return

    dist_path = Path(__file__).parent / "frontend" / "dist"
    if not await hass.async_add_executor_job(dist_path.is_dir):
        _LOGGER.error("Frontend assets directory is missing: %s", dist_path)
        return

    translations_path = dist_path / "translations"
    static_paths: list[StaticPathConfig] = [
        StaticPathConfig(
            url_path="/city_visitor_parking",
            path=str(dist_path),
            cache_headers=False,
        )
    ]
    if await hass.async_add_executor_job(translations_path.is_dir):
        static_paths.append(
            StaticPathConfig(
                url_path="/city_visitor_parking/translations",
                path=str(translations_path),
                cache_headers=True,
            )
        )
    else:
        ha_cvp_version, pycvp_version = await async_get_versions(hass)
        _LOGGER.warning(
            "%s",
            build_log_block(
                "frontend translations directory missing",
                {"path": str(translations_path)},
                ha_cvp_version=ha_cvp_version,
                pycvp_version=pycvp_version,
            ),
        )

    await http.async_register_static_paths(static_paths)
    data["frontend_registered"] = True


async def _async_register_lovelace_resources(
    hass: HomeAssistant, _component: str
) -> None:
    """Ensure the Lovelace resources exist for the cards."""
    data: dict[str, object] = hass.data.setdefault(DOMAIN, {})
    if data.get("lovelace_resources_registered") or hass.config.safe_mode:
        return

    resources_store = await _async_get_resource_store(hass, data)
    if resources_store is None:
        return

    desired_urls = await _async_get_desired_resource_urls(hass)
    if desired_urls is None:
        return

    await _async_update_lovelace_resources(resources_store, desired_urls)
    data["lovelace_resources_registered"] = True


async def _async_get_resource_store(
    hass: HomeAssistant, data: dict[str, object]
) -> _ResourceStorage | None:
    """Return the resource store when Lovelace storage is available."""
    lovelace_data = hass.data.get(LOVELACE_DATA)
    if lovelace_data is None:
        return None

    resources = lovelace_data.resources
    if not isinstance(resources, ResourceStorageCollection):
        _LOGGER.debug("Lovelace resources are not storage-based, skipping")
        data["lovelace_resources_registered"] = True
        return None

    resources_store = cast("_ResourceStorage", resources)
    if not resources_store.loaded:
        await resources_store.async_load()
        resources_store.loaded = True
    return resources_store


async def _async_get_desired_resource_urls(
    hass: HomeAssistant,
) -> dict[str, str] | None:
    """Return desired Lovelace resource URLs with cache-busting versions."""
    dist_path = Path(__file__).parent / "frontend" / "dist"
    if not await hass.async_add_executor_job(dist_path.is_dir):
        _LOGGER.error("Frontend assets directory is missing: %s", dist_path)
        return None

    desired_files: list[str] = [
        "city-visitor-parking-card.js",
    ]
    desired_urls: dict[str, str] = {}
    for filename in desired_files:
        base_url = f"/city_visitor_parking/{filename}"
        file_path = dist_path / filename
        try:
            version = int(await hass.async_add_executor_job(_stat_mtime, file_path))
            desired_urls[base_url] = f"{base_url}?v={version}"
        except FileNotFoundError:
            desired_urls[base_url] = base_url
    return desired_urls


async def _async_update_lovelace_resources(
    resources_store: _ResourceStorage, desired_urls: dict[str, str]
) -> None:
    """Sync Lovelace resources with the expected frontend bundles."""
    items = resources_store.async_items()
    update_item = resources_store.async_update_item
    create_item = resources_store.async_create_item
    seen: set[str] = set()
    for item in items:
        item_url = item.get(CONF_URL)
        if not isinstance(item_url, str):
            continue
        base_url = item_url.split("?", 1)[0]
        desired_url = desired_urls.get(base_url)
        if not desired_url:
            continue
        seen.add(base_url)
        updates: dict[str, object] = {}
        if item_url != desired_url:
            updates[CONF_URL] = desired_url
        if item.get(CONF_TYPE) != "module":
            updates[CONF_RESOURCE_TYPE_WS] = "module"
        if updates:
            item_id = item.get(CONF_ID)
            if isinstance(item_id, str):
                await update_item(item_id, updates)

    for base_url, url in desired_urls.items():
        if base_url in seen:
            continue
        await create_item({CONF_RESOURCE_TYPE_WS: "module", CONF_URL: url})


def _stat_mtime(path: Path) -> float:
    """Return the modification time for a path."""
    return path.stat().st_mtime
