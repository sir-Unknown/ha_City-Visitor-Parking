"""Provider authentication helpers for the City visitor parking integration."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HassJob, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from .const import AUTH_RETRY_DELAYS, CONF_PERMIT_ID, DOMAIN

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import CALLBACK_TYPE, HomeAssistant
    from pycityvisitorparking.provider.base import BaseProvider

    from .runtime_data import CityVisitorParkingConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class _AuthRetry:
    """Automatic retries of one entry since its login was last accepted."""

    attempts: int = 0
    cancel: CALLBACK_TYPE | None = None


# Kept outside the entry's runtime data: that does not exist when setup fails.
_AUTH_RETRIES: Final[HassKey[dict[str, _AuthRetry]]] = HassKey(f"{DOMAIN}_auth_retries")


@callback
def async_schedule_auth_retry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> None:
    """Reload the entry later, because a refused login may be temporary.

    Home Assistant does not try again by itself after an authentication failure,
    while some providers answer too many requests like a wrong password. The
    reload also closes the open reauth request. The number of retries is limited,
    so a password that really is wrong is not sent over and over again.
    """
    retry = hass.data.setdefault(_AUTH_RETRIES, {}).setdefault(
        entry.entry_id, _AuthRetry()
    )
    if retry.cancel is not None:
        retry.cancel()
        retry.cancel = None
    if retry.attempts >= len(AUTH_RETRY_DELAYS):
        _LOGGER.debug("No automatic login retries left for %s", entry.title)
        return

    async def _async_retry(_now: datetime) -> None:
        """Reload the entry when it is still waiting for a working login."""
        retry.cancel = None
        if entry.disabled_by or entry.state not in (
            ConfigEntryState.SETUP_ERROR,
            ConfigEntryState.LOADED,
        ):
            return
        retry.attempts += 1
        await hass.config_entries.async_reload(entry.entry_id)
        # Another error can also end setup for good; keep the remaining retries
        # going then. A refused login has already scheduled the next one.
        if entry.state is ConfigEntryState.SETUP_ERROR and retry.cancel is None:
            async_schedule_auth_retry(hass, entry)

    delay = AUTH_RETRY_DELAYS[retry.attempts]
    _LOGGER.debug("Login for %s was refused; retrying in %s", entry.title, delay)
    retry.cancel = async_call_later(
        hass, delay, HassJob(_async_retry, cancel_on_shutdown=True)
    )


@callback
def async_clear_auth_retry(
    hass: HomeAssistant, entry: CityVisitorParkingConfigEntry
) -> None:
    """Forget the retries of an entry that works again or is removed."""
    retry = hass.data.get(_AUTH_RETRIES, {}).pop(entry.entry_id, None)
    if retry is not None and retry.cancel is not None:
        retry.cancel()


def has_stored_credentials(entry: CityVisitorParkingConfigEntry) -> bool:
    """Return whether the entry carries credentials usable for a login."""
    return bool(entry.data.get(CONF_USERNAME)) and bool(entry.data.get(CONF_PASSWORD))


async def async_provider_login(
    entry: CityVisitorParkingConfigEntry, provider: BaseProvider
) -> None:
    """Authenticate a provider with the credentials stored on the config entry.

    Shared by initial setup and by the runtime recovery path in the
    coordinator, so a session that has to be re-established while the entry is
    running is established exactly the way a manual reload would establish it.

    Anything the provider resolves during login stays inside the library and is
    reused on reauthentication, so nothing is persisted on the entry.

    Library errors are raised unchanged; callers decide how to surface them.
    """
    login_started = time.perf_counter()
    try:
        await provider.login(
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            # Passes the permit_id so providers can skip auto-detection when
            # multiple config entries share the same provider.
            permit_id=entry.data.get(CONF_PERMIT_ID),
        )
    finally:
        _LOGGER.debug(
            "Provider login duration for %s (permit %s): %.3fs",
            entry.title,
            entry.data.get(CONF_PERMIT_ID),
            time.perf_counter() - login_started,
        )
