"""Config flow for City visitor parking."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from datetime import date, time
from functools import partial
from importlib import resources
from typing import TYPE_CHECKING, Final, cast

import probatio as vol
import yaml
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import aiohttp_client, selector
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
from pycityvisitorparking import (
    RESERVATION_TARGET_SELECTION_FREE_INPUT,
    AuthError,
    NetworkError,
)
from pycityvisitorparking.exceptions import (
    PyCityVisitorParkingError,
    RateLimitError,
    ServiceUnavailableError,
    ValidationError,
)

from .client import async_create_client
from .const import (
    CONF_API_URL,
    CONF_AUTO_END,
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
    WEEKDAY_KEYS,
)
from .helpers import (
    get_attr,
    normalize_override_windows,
    normalize_parking_area_ids,
    parse_comma_separated,
    reservation_target_paid_hours_only,
)
from .models import ProviderConfig
from .time_windows import format_paid_week
from .version import async_get_versions, build_log_block

if TYPE_CHECKING:
    from .runtime_data import CityVisitorParkingRuntimeData

SECTION_OPERATING_TIMES: Final[str] = "operating_times"
SECTION_FREE_DATES: Final[str] = "free_parking_dates"

_AUTH_SCHEMA: Final[vol.Schema] = vol.Schema(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
    }
)

WEEKDAY_LABELS: Final[dict[str, str]] = {
    "mon": "monday",
    "tue": "tuesday",
    "wed": "wednesday",
    "thu": "thursday",
    "fri": "friday",
    "sat": "saturday",
    "sun": "sunday",
}

_LOGGER = logging.getLogger(__name__)


@config_entries.HANDLERS.register(DOMAIN)
class CityVisitorParkingConfigFlow(config_entries.ConfigFlow):
    """Handle a config flow for City visitor parking."""

    VERSION = 1
    MINOR_VERSION = 4

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._providers: dict[str, ProviderConfig] = {}
        self._provider_config: ProviderConfig | None = None
        self._credentials: dict[str, str] = {}
        self._reauth_entry: config_entries.ConfigEntry | None = None
        # Permit id -> selector label of the permits offered in the permit step.
        self._permit_options: dict[str, str] = {}

    def is_matching(self, other_flow: CityVisitorParkingConfigFlow) -> bool:
        """Return True if other_flow matches this flow."""
        return False

    async def async_step_user(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step."""
        self._providers = await async_load_providers(self.hass)
        errors: dict[str, str] = {}

        if user_input is None:
            return self._show_user_form(user_input, errors)

        selected = cast("str", user_input[CONF_MUNICIPALITY])
        username = cast("str", user_input[CONF_USERNAME])
        password = cast("str", user_input[CONF_PASSWORD])
        self._credentials = {CONF_USERNAME: username, CONF_PASSWORD: password}

        self._provider_config = self._resolve_provider_config(selected)
        if self._provider_config is None:
            errors["base"] = "invalid_municipality"
            return self._show_user_form(user_input, errors)
        permits = await self._async_validate_credentials(username, password, errors)
        if errors:
            return self._show_user_form(user_input, errors)

        return await self._async_select_permit(permits)

    async def async_step_permit(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Let the user choose one of several permits of the account."""
        if user_input is not None:
            # The selector only accepts the offered permit ids.
            return await self._async_create_entry_for_permit(
                cast("str", user_input[CONF_PERMIT_ID])
            )

        return self.async_show_form(
            step_id="permit",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PERMIT_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=permit_id, label=label)
                                for permit_id, label in self._permit_options.items()
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_auth(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the authentication step."""
        return await self._async_handle_auth(user_input, step_id="auth")

    def _entry_from_context(self) -> config_entries.ConfigEntry | None:
        """Return the config entry referenced by the flow context, or None."""
        entry_id = self.context.get("entry_id")
        if not isinstance(entry_id, str):
            return None
        return self.hass.config_entries.async_get_entry(entry_id)

    async def async_step_reauth(
        self, _user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle reauthentication."""
        entry = self._entry_from_context()
        if entry is None:
            return self.async_abort(reason="unknown")

        self._reauth_entry = entry
        self._provider_config = ProviderConfig(
            provider_id=entry.data[CONF_PROVIDER_ID],
            municipality_name=entry.data[CONF_MUNICIPALITY],
            base_url=entry.data.get(CONF_BASE_URL),
            api_url=entry.data.get(CONF_API_URL),
        )
        self.context["title_placeholders"] = {"name": entry.title}
        return await self.async_step_reauth_confirm()

    async def async_step_reconfigure(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle reconfiguration."""
        entry = self._entry_from_context()
        if entry is None:
            return self.async_abort(reason="unknown")

        if user_input is None:
            self.context["title_placeholders"] = {"name": entry.title}
            schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_BASE_URL,
                        default=entry.data.get(CONF_BASE_URL, ""),
                    ): cv.string,
                    vol.Optional(
                        CONF_API_URL,
                        default=entry.data.get(CONF_API_URL, ""),
                    ): cv.string,
                }
            )
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=schema,
                description_placeholders={"name": entry.title},
            )

        base_url = _normalize_optional_text(user_input.get(CONF_BASE_URL))
        api_url = _normalize_optional_text(user_input.get(CONF_API_URL))

        provider_id = entry.data.get(CONF_PROVIDER_ID)
        municipality = entry.data.get(CONF_MUNICIPALITY)
        permit_id = entry.data.get(CONF_PERMIT_ID)
        if not provider_id or not municipality or not permit_id:
            return self.async_abort(reason="unknown")

        await self.async_set_unique_id(
            build_unique_id(
                ProviderConfig(
                    provider_id=provider_id,
                    municipality_name=municipality,
                    base_url=base_url,
                    api_url=api_url,
                ),
                permit_id,
            )
        )
        self._abort_if_unique_id_mismatch(reason="wrong_account")

        return self.async_update_reload_and_abort(
            entry,
            data_updates={
                CONF_BASE_URL: base_url,
                CONF_API_URL: api_url,
            },
            reason="reconfigure_successful",
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm reauthentication."""
        return await self._async_handle_auth(user_input, step_id="reauth_confirm")

    async def _async_handle_auth(
        self, user_input: dict[str, object] | None, *, step_id: str
    ) -> config_entries.ConfigFlowResult:
        """Validate credentials and move to the next step."""
        errors: dict[str, str] = {}
        if user_input is None:
            return self._show_auth_form(step_id, user_input, errors)

        username = cast("str", user_input[CONF_USERNAME])
        password = cast("str", user_input[CONF_PASSWORD])
        self._credentials = {CONF_USERNAME: username, CONF_PASSWORD: password}

        permits = await self._async_validate_credentials(
            username,
            password,
            errors,
            # Reauth validates the login exactly as the entry will use it.
            permit_id=self._reauth_entry.data.get(CONF_PERMIT_ID)
            if self._reauth_entry is not None
            else None,
        )
        if errors:
            return self._show_auth_form(step_id, user_input, errors)

        if self._reauth_entry is not None:
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                data_updates=self._credentials,
                reason="reauth_successful",
            )

        return await self._async_select_permit(permits)

    def _show_auth_form(
        self,
        step_id: str,
        user_input: Mapping[str, object] | None,
        errors: dict[str, str],
    ) -> config_entries.ConfigFlowResult:
        """Show the credential form with the username filled in, never the password."""
        # A retry keeps what was typed; a fresh reauth form starts from the
        # username stored on the entry, which stays the same across reauths.
        username = (
            user_input.get(CONF_USERNAME)
            if user_input is not None
            else self._reauth_entry.data.get(CONF_USERNAME)
            if self._reauth_entry is not None
            else None
        )
        suggested_values: dict[str, object] = {}
        if username:
            suggested_values[CONF_USERNAME] = username
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _AUTH_SCHEMA, suggested_values
            ),
            errors=errors,
        )

    def _show_user_form(
        self, user_input: Mapping[str, object] | None, errors: dict[str, str]
    ) -> config_entries.ConfigFlowResult:
        """Show the initial municipality and credential form."""
        schema = vol.Schema(
            {
                vol.Required(CONF_MUNICIPALITY): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=provider.municipality_name,
                                label=provider.municipality_name,
                            )
                            for provider in sorted(
                                self._providers.values(),
                                key=lambda p: p.municipality_name,
                            )
                        ],
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                        sort=True,
                    )
                ),
                vol.Required(CONF_USERNAME): cv.string,
                vol.Required(CONF_PASSWORD): cv.string,
            }
        )
        suggested_values: dict[str, object] = {}
        if user_input is not None:
            suggested_values.update(user_input)
            suggested_values.pop(CONF_PASSWORD, None)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, suggested_values),
            errors=errors,
        )

    def _resolve_provider_config(self, selection: str) -> ProviderConfig | None:
        """Resolve a typed municipality selection to a known provider config."""
        if provider_config := self._providers.get(selection):
            return provider_config

        normalized_selection = slugify(selection)
        for key, provider in self._providers.items():
            if provider.municipality_name.casefold() == selection.casefold():
                return provider
            if slugify(provider.municipality_name) == normalized_selection:
                return provider
            if slugify(key) == normalized_selection:
                return provider

        return None

    async def _async_select_permit(
        self, permits: list[tuple[str, str]]
    ) -> config_entries.ConfigFlowResult:
        """Create the entry for the only permit, or ask which permit to add."""
        if self._provider_config is None:
            return self.async_abort(reason="unknown")
        if len(permits) == 1:
            return await self._async_create_entry_for_permit(permits[0][0])

        # Each permit is its own entry; offer only the permits not added yet.
        configured = self._async_current_ids(include_ignore=False)
        self._permit_options = {
            permit_id: label
            for permit_id, label in permits
            if build_unique_id(self._provider_config, permit_id) not in configured
        }
        # Counts only: names and ids stay out of the log.
        _LOGGER.debug(
            "Account has %s permits; %s not configured yet",
            len(permits),
            len(self._permit_options),
        )
        if not self._permit_options:
            return self.async_abort(reason="all_permits_configured")
        return await self.async_step_permit()

    async def _async_create_entry_for_permit(
        self, permit_id: str
    ) -> config_entries.ConfigFlowResult:
        """Create a config entry for the selected permit."""
        if self._provider_config is None:
            return self.async_abort(reason="unknown")

        unique_id = build_unique_id(self._provider_config, permit_id)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        title = f"{self._provider_config.municipality_name} - {permit_id}"

        data = {
            CONF_PROVIDER_ID: self._provider_config.provider_id,
            CONF_MUNICIPALITY: self._provider_config.municipality_name,
            CONF_BASE_URL: self._provider_config.base_url,
            CONF_API_URL: self._provider_config.api_url,
            CONF_GUI_URL: self._provider_config.gui_url,
            CONF_PERMIT_ID: permit_id,
            **self._credentials,
        }

        return self.async_create_entry(title=title, data=data)

    async def _async_validate_credentials(
        self,
        username: str,
        password: str,
        errors: dict[str, str],
        *,
        permit_id: str | None = None,
    ) -> list[tuple[str, str]]:
        """Validate credentials and return the account's permits as (id, label)."""
        if self._provider_config is None:
            errors["base"] = "unknown"
            return []

        error_key: str | None = None
        permits: Sequence[object] = []
        ha_cvp_version, pycvp_version = await async_get_versions(self.hass)
        # Short-lived session with its own cookie jar; closed after the check.
        # auto_cleanup=False: no entry owns it, so detach() it ourselves.
        session = aiohttp_client.async_create_clientsession(
            self.hass, auto_cleanup=False
        )
        try:
            client = await async_create_client(self._provider_config, session)
            provider = await client.get_provider(
                self._provider_config.provider_id,
                base_url=self._provider_config.base_url,
                api_uri=self._provider_config.api_url,
                request_context=self._provider_config.municipality_name,
                ha_cvp_version=ha_cvp_version,
                pycvp_version=pycvp_version,
            )
            await provider.login(
                username=username, password=password, permit_id=permit_id
            )
            permits = await provider.list_permits()
        except AuthError as err:
            _LOGGER.debug(
                "%s",
                build_log_block(
                    "login failed",
                    {"error-type": type(err).__name__, "error": str(err)},
                    provider=self._provider_config.provider_id,
                    city=self._provider_config.municipality_name,
                    ha_cvp_version=ha_cvp_version,
                    pycvp_version=pycvp_version,
                ),
            )
            error_key = "invalid_auth"
        except NetworkError:
            error_key = "cannot_connect"
        except RateLimitError as err:
            _LOGGER.debug(
                "%s",
                build_log_block(
                    "login rate-limited",
                    {"error-type": type(err).__name__, "error": str(err)},
                    provider=self._provider_config.provider_id,
                    city=self._provider_config.municipality_name,
                    ha_cvp_version=ha_cvp_version,
                    pycvp_version=pycvp_version,
                ),
            )
            error_key = "rate_limit"
        except ServiceUnavailableError as err:
            _LOGGER.debug(
                "%s",
                build_log_block(
                    "login service unavailable",
                    {"error-type": type(err).__name__, "error": str(err)},
                    provider=self._provider_config.provider_id,
                    city=self._provider_config.municipality_name,
                    ha_cvp_version=ha_cvp_version,
                    pycvp_version=pycvp_version,
                ),
            )
            error_key = "service_unavailable"
        except PyCityVisitorParkingError as err:
            _LOGGER.debug(
                "%s",
                build_log_block(
                    "login provider error",
                    {"error-type": type(err).__name__, "error": str(err)},
                    provider=self._provider_config.provider_id,
                    city=self._provider_config.municipality_name,
                    ha_cvp_version=ha_cvp_version,
                    pycvp_version=pycvp_version,
                ),
            )
            error_key = "unknown"
        # Allowed in config flow
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOGGER.debug(
                "%s",
                build_log_block(
                    "login unexpected error",
                    {"error-type": type(err).__name__, "error": str(err)},
                    provider=self._provider_config.provider_id,
                    city=self._provider_config.municipality_name,
                    ha_cvp_version=ha_cvp_version,
                    pycvp_version=pycvp_version,
                ),
            )
            error_key = "unknown"
        finally:
            session.detach()

        if error_key is not None:
            errors["base"] = error_key
            return []

        options: list[tuple[str, str]] = []
        for permit in permits:
            permit_id_value = get_attr(permit, "id")
            if not permit_id_value:
                continue
            name = get_attr(permit, "name")
            # The name tells permits apart; the id is what the entry title shows.
            label = f"{name} ({permit_id_value})" if name else str(permit_id_value)
            options.append((str(permit_id_value), label))
        _LOGGER.debug(
            "Login validated for %s: %s permits returned, %s usable",
            self._provider_config.municipality_name,
            len(permits),
            len(options),
        )
        if not options:
            errors["base"] = "no_permits"
        return options

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow handler."""
        return CityVisitorParkingOptionsFlow(config_entry)


class CityVisitorParkingOptionsFlow(config_entries.OptionsFlow):
    """Handle options for City visitor parking."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry: config_entries.ConfigEntry = config_entry

    async def async_step_init(
        self, user_input: dict[str, object] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the options flow."""
        errors: dict[str, str] = {}
        if user_input is not None:
            section_input = user_input.get(SECTION_OPERATING_TIMES)
            if not isinstance(section_input, Mapping):
                section_input = {}
            overrides, free_weekdays = _build_overrides(
                cast("Mapping[str, object]", section_input),
                errors,
            )
            free_dates_section = user_input.get(SECTION_FREE_DATES)
            if not isinstance(free_dates_section, Mapping):
                free_dates_section = {}
            raw_free_dates = cast("Mapping[str, object]", free_dates_section).get(
                CONF_FREE_DATES, ""
            )
            free_dates = _normalize_free_dates(cast("str", raw_free_dates), errors)
            if errors:
                return await self._async_show_form(user_input, errors)
            (
                favorite_parking_areas,
                favorite_errors,
            ) = await self._async_favorite_parking_areas(user_input)
            if favorite_errors:
                return await self._async_show_form(user_input, favorite_errors)

            options: dict[str, object] = {
                CONF_AUTO_END: cast("bool", user_input[CONF_AUTO_END]),
                CONF_FREE_DATES: free_dates,
                CONF_FREE_WEEKDAYS: free_weekdays,
                CONF_OPERATING_TIME_OVERRIDES: overrides,
            }
            if favorite_parking_areas:
                options[CONF_FAVORITE_PARKING_AREAS] = favorite_parking_areas
            # Keep the stored default parking area when the form could not offer the
            # field (entry not loaded, or the permit has one parking area right now).
            default_parking_area = user_input.get(
                CONF_DEFAULT_PARKING_AREA,
                self._config_entry.options.get(CONF_DEFAULT_PARKING_AREA),
            )
            if isinstance(default_parking_area, str) and default_parking_area:
                options[CONF_DEFAULT_PARKING_AREA] = default_parking_area
            return self.async_create_entry(title="", data=options)

        return await self._async_show_form(user_input, errors)

    def _loaded_runtime(self) -> CityVisitorParkingRuntimeData | None:
        """Return the runtime data of the entry, or None while it is not loaded."""
        if self._config_entry.state is not config_entries.ConfigEntryState.LOADED:
            return None
        return cast(
            "CityVisitorParkingRuntimeData | None",
            getattr(self._config_entry, "runtime_data", None),
        )

    def _favorite_parking_areas_runtime(self) -> CityVisitorParkingRuntimeData | None:
        """Return the runtime data when favorite parking areas can be set, else None.

        Only a provider that resolves parking area IDs it does not list can fetch the
        paid hours of a favorite, and checking an ID needs the loaded entry.
        """
        runtime = self._loaded_runtime()
        if (
            getattr(
                getattr(runtime, "provider", None), "reservation_target_selection", None
            )
            != RESERVATION_TARGET_SELECTION_FREE_INPUT
        ):
            return None
        return runtime

    async def _async_favorite_parking_areas(
        self, user_input: Mapping[str, object]
    ) -> tuple[list[str], dict[str, str]]:
        """Return the favorite parking area IDs to store and the form errors.

        Without the field in the form the stored IDs are kept. An ID that is already
        stored or listed for the permit needs no check; any other ID is resolved by the
        provider, which rejects an unknown one. The first failing ID stops the check.
        """
        stored = normalize_parking_area_ids(
            self._config_entry.options.get(CONF_FAVORITE_PARKING_AREAS)
        )
        runtime = self._favorite_parking_areas_runtime()
        if CONF_FAVORITE_PARKING_AREAS not in user_input or runtime is None:
            return stored, {}
        favorite_parking_areas = normalize_parking_area_ids(
            user_input[CONF_FAVORITE_PARKING_AREAS]
        )
        known = {
            *stored,
            *(area.parking_area_id for area in runtime.coordinator.data.parking_areas),
        }
        for parking_area_id in favorite_parking_areas:
            if parking_area_id in known:
                continue
            try:
                await runtime.coordinator.async_call_with_relogin(
                    partial(runtime.provider.get_reservation_target, parking_area_id)
                )
            except ValidationError:
                return favorite_parking_areas, {
                    CONF_FAVORITE_PARKING_AREAS: "invalid_parking_area"
                }
            except PyCityVisitorParkingError as err:
                _LOGGER.debug(
                    "Checking a favorite parking area failed for %s: %s",
                    self._config_entry.title,
                    type(err).__name__,
                )
                return favorite_parking_areas, {"base": "cannot_connect"}
        return favorite_parking_areas, {}

    async def _async_parking_area_choices(self) -> list[selector.SelectOptionDict]:
        """Return translated labels for the permit's selectable parking areas."""
        runtime = self._loaded_runtime()
        if runtime is None:
            return []
        data = runtime.coordinator.data
        if len(data.parking_areas) <= 1:
            return []

        if not reservation_target_paid_hours_only(runtime.provider):
            return [
                selector.SelectOptionDict(
                    value=area.parking_area_id,
                    label=(
                        f"{area.name} ({area.description})"
                        if area.description
                        else area.name
                    ),
                )
                for area in data.parking_areas
            ]

        translations = await async_get_translations(
            self.hass, self.hass.config.language, "common", [DOMAIN]
        )
        prefix = f"component.{DOMAIN}.common.parking_area_schedule_"
        day_names = [translations[f"{prefix}{day}"] for day in WEEKDAY_KEYS]
        no_paid_hours = translations[f"{prefix}no_paid_hours"]
        now = dt_util.now()
        choices: list[selector.SelectOptionDict] = []
        for area in data.parking_areas:
            label = area.name
            if area.parking_area_id != data.provider_default_parking_area_id:
                summary = (
                    format_paid_week(area.paid_hours, now, day_names) or no_paid_hours
                )
                label = f"{label} ({summary})"
            choices.append(
                selector.SelectOptionDict(value=area.parking_area_id, label=label)
            )
        return choices

    async def _async_show_form(
        self, user_input: dict[str, object] | None, errors: dict[str, str]
    ) -> config_entries.ConfigFlowResult:
        """Show the options form."""
        overrides = self._config_entry.options.get(CONF_OPERATING_TIME_OVERRIDES, {})
        if not isinstance(overrides, Mapping):
            overrides = {}
        overrides = cast("Mapping[str, object]", overrides)
        defaults = {CONF_AUTO_END: self._config_entry.options.get(CONF_AUTO_END, False)}
        if user_input is not None:
            raw_auto_end = user_input.get(CONF_AUTO_END)
            if isinstance(raw_auto_end, bool):
                defaults[CONF_AUTO_END] = raw_auto_end

        raw_free_weekdays = self._config_entry.options.get(CONF_FREE_WEEKDAYS, [])
        free_weekdays: list[str] = (
            list(raw_free_weekdays) if isinstance(raw_free_weekdays, list) else []
        )

        if user_input is None:
            free_dates_value = str(self._config_entry.options.get(CONF_FREE_DATES, ""))
        else:
            free_dates_section = user_input.get(SECTION_FREE_DATES)
            raw = (
                free_dates_section.get(CONF_FREE_DATES)
                if isinstance(free_dates_section, Mapping)
                else None
            )
            free_dates_value = raw if isinstance(raw, str) else ""

        expanded_times = _should_expand_overrides(overrides, free_weekdays, user_input)
        expanded_free = bool(free_dates_value.strip())

        schema: dict[object, object] = {
            vol.Required(CONF_AUTO_END, default=defaults[CONF_AUTO_END]): cv.boolean,
        }

        if self._favorite_parking_areas_runtime() is not None:
            # Parking areas the provider does not list, kept with their paid hours.
            favorite_parking_areas: object = self._config_entry.options.get(
                CONF_FAVORITE_PARKING_AREAS, []
            )
            if user_input is not None and CONF_FAVORITE_PARKING_AREAS in user_input:
                favorite_parking_areas = user_input[CONF_FAVORITE_PARKING_AREAS]
            schema[
                vol.Optional(
                    CONF_FAVORITE_PARKING_AREAS,
                    default=normalize_parking_area_ids(favorite_parking_areas),
                )
            ] = selector.TextSelector(selector.TextSelectorConfig(multiple=True))

        parking_areas = await self._async_parking_area_choices()
        if parking_areas:
            # The stored default may be gone; fall back to the first known area.
            parking_area_ids = [area["value"] for area in parking_areas]
            default_parking_area = self._config_entry.options.get(
                CONF_DEFAULT_PARKING_AREA
            )
            if user_input is not None and isinstance(
                user_input.get(CONF_DEFAULT_PARKING_AREA), str
            ):
                default_parking_area = user_input[CONF_DEFAULT_PARKING_AREA]
            if default_parking_area not in parking_area_ids:
                default_parking_area = parking_area_ids[0]
            schema[
                vol.Required(CONF_DEFAULT_PARKING_AREA, default=default_parking_area)
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=parking_areas,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        day_schema = _build_day_schema(overrides, free_weekdays, user_input)
        schema[vol.Required(SECTION_OPERATING_TIMES)] = section(
            vol.Schema(day_schema), {"collapsed": not expanded_times}
        )

        free_dates_schema = {
            vol.Optional(
                CONF_FREE_DATES, description={"suggested_value": free_dates_value}
            ): selector.TextSelector(selector.TextSelectorConfig()),
        }
        schema[vol.Required(SECTION_FREE_DATES)] = section(
            vol.Schema(free_dates_schema), {"collapsed": not expanded_free}
        )

        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(schema), errors=errors
        )


def build_unique_id(provider: ProviderConfig, permit_id: str) -> str:
    """Build a stable unique id for config entries."""
    municipality_slug = slugify(provider.municipality_name)
    return f"{provider.provider_id}:{permit_id}:{municipality_slug}"


def _build_overrides(
    user_input: Mapping[str, object], errors: dict[str, str]
) -> tuple[dict[str, list[dict[str, str]]], list[str]]:
    """Build operating time overrides and free weekdays from user input."""
    overrides: dict[str, list[dict[str, str]]] = {}
    free_weekdays: list[str] = []
    for day in WEEKDAY_KEYS:
        free_key = _day_free_key(day)
        if user_input.get(free_key) is True:
            free_weekdays.append(day)
            continue
        day_key = _day_windows_key(day)
        windows = _parse_time_windows(user_input.get(day_key), errors)
        if errors:
            return {}, []
        if not windows:
            continue
        overrides[day] = windows
    return overrides, free_weekdays


async def async_load_providers(hass: HomeAssistant) -> dict[str, ProviderConfig]:
    """Load providers from the packaged YAML file."""
    demo_mode: bool = hass.data.get(DOMAIN, {}).get(CONF_DEMO_MODE, False)
    return await hass.async_add_executor_job(_load_providers_sync, demo_mode)


def _load_providers_sync(demo_mode: bool = False) -> dict[str, ProviderConfig]:
    """Load provider definitions from disk in a worker thread."""
    with (
        resources.files(__package__)
        .joinpath("providers.yaml")
        .open("r", encoding="utf-8") as file
    ):
        data = cast("dict[str, dict[str, object]]", yaml.safe_load(file) or {})

    providers: dict[str, ProviderConfig] = {}
    for key, config in data.items():
        provider_id = str(config["provider_id"])
        if provider_id == "demo" and not demo_mode:
            continue
        providers[key] = ProviderConfig(
            provider_id=provider_id,
            municipality_name=str(config["municipality_name"]),
            base_url=_normalize_optional_text(config.get("base_url")),
            api_url=_normalize_optional_text(config.get("api_url")),
            gui_url=_normalize_optional_text(config.get("gui_url")),
        )
    return providers


def _parse_time(value: object) -> time | None:
    """Parse time strings into time objects."""
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        if not value:
            return None
        return dt_util.parse_time(value)
    return None


def _format_time(value: time | None) -> str | None:
    """Format a time object for selector defaults."""
    if value is None:
        return None
    return value.replace(microsecond=0).strftime("%H:%M")


def _format_override_windows(value: object) -> str:
    """Format overrides into a comma-separated string."""
    windows = normalize_override_windows(value)
    if not windows:
        return ""
    formatted: list[str] = []
    for window in windows:
        start = _parse_time(window.get("start"))
        end = _parse_time(window.get("end"))
        if start is None or end is None:
            continue
        formatted.append(f"{start:%H:%M}-{end:%H:%M}")
    return ", ".join(formatted)


def _parse_time_windows(value: object, errors: dict[str, str]) -> list[dict[str, str]]:
    """Parse a comma-separated time window string."""
    if value is None:
        return []
    if not isinstance(value, str):
        errors["base"] = "invalid_override_format"
        return []

    raw = value.strip()
    if not raw:
        return []

    windows: list[dict[str, str]] = []
    error_key: str | None = None
    for segment in [part.strip() for part in raw.split(",") if part.strip()]:
        if "-" not in segment:
            error_key = "invalid_override_format"
            break
        start_raw, end_raw = (part.strip() for part in segment.split("-", 1))
        if not start_raw or not end_raw:
            error_key = "invalid_override_format"
            break
        start = _parse_time(start_raw)
        end = _parse_time(end_raw)
        if start is None or end is None:
            error_key = "invalid_override_format"
            break
        if end <= start:
            error_key = "invalid_time_range"
            break
        windows.append(
            {
                "start": _format_time(start) or "",
                "end": _format_time(end) or "",
            }
        )
    if error_key is not None:
        errors["base"] = error_key
        return []
    return windows


def _day_windows_key(day: str) -> str:
    """Return the field key for a weekday's window input."""
    return f"{WEEKDAY_LABELS[day]}_paid_hours"


def _day_free_key(day: str) -> str:
    """Return the field key for a weekday's free parking checkbox."""
    return f"{WEEKDAY_LABELS[day]}_free_parking"


def _should_expand_overrides(
    overrides: Mapping[str, object],
    free_weekdays: list[str],
    user_input: dict[str, object] | None,
) -> bool:
    """Return True when the overrides section should be expanded."""
    if free_weekdays or any(
        normalize_override_windows(overrides.get(day)) for day in WEEKDAY_KEYS
    ):
        return True
    if user_input is None:
        return False
    section_input = user_input.get(SECTION_OPERATING_TIMES, {})
    if not isinstance(section_input, Mapping):
        return False
    section_input = cast("Mapping[str, object]", section_input)
    for day in WEEKDAY_KEYS:
        raw_free = section_input.get(_day_free_key(day))
        if isinstance(raw_free, bool) and raw_free:
            return True
        raw_windows = section_input.get(_day_windows_key(day))
        if isinstance(raw_windows, str) and raw_windows.strip():
            return True
    return False


def _build_day_schema(
    overrides: Mapping[str, object],
    free_weekdays: list[str],
    user_input: dict[str, object] | None,
) -> dict[object, object]:
    """Build the schema for weekday override inputs."""
    day_schema: dict[object, object] = {}
    section_input = (
        user_input.get(SECTION_OPERATING_TIMES) if user_input is not None else None
    )

    for day in WEEKDAY_KEYS:
        day_key = _day_windows_key(day)
        free_key = _day_free_key(day)

        if user_input is None:
            is_free = day in free_weekdays
            windows = "" if is_free else _format_override_windows(overrides.get(day))
        else:
            if isinstance(section_input, Mapping):
                is_free = section_input.get(free_key) is True
                raw = section_input.get(day_key)
            else:
                is_free = False
                raw = None
            windows = raw if isinstance(raw, str) and not is_free else ""

        # HA drops empty inputs. Suggest stored values without filling omitted fields.
        day_schema[vol.Optional(free_key, description={"suggested_value": is_free})] = (
            selector.BooleanSelector()
        )
        day_schema[vol.Optional(day_key, description={"suggested_value": windows})] = (
            selector.TextSelector(selector.TextSelectorConfig())
        )

    return day_schema


_FREE_DATE_ANNUAL_RE = re.compile(r"^(\d{2})-(\d{2})$")
_FREE_DATE_ONCE_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")


def _is_valid_free_date(entry: str) -> bool:
    """Return True if entry is a valid DD-MM or DD-MM-YYYY date string."""
    m = _FREE_DATE_ANNUAL_RE.match(entry)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        try:
            date(dt_util.now().year, month, day)
            return True
        except ValueError:
            return False
    m = _FREE_DATE_ONCE_RE.match(entry)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            date(year, month, day)
            return True
        except ValueError:
            return False
    return False


def _normalize_free_dates(value: str, errors: dict[str, str]) -> str:
    """Normalize and validate a comma-separated free-dates string.

    Invalid entries set errors['base'] and cause an empty string to be returned.
    """
    entries = parse_comma_separated(value)
    for entry in entries:
        if not _is_valid_free_date(entry):
            errors["base"] = "invalid_free_date_format"
            return ""
    return ", ".join(entries)


def _normalize_optional_text(value: object) -> str | None:
    """Normalize optional text input to None or a stripped string."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None
