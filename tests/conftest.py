"""Test configuration for City visitor parking."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import StrEnum
from types import ModuleType
from typing import Any, cast

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"  # pylint: disable=invalid-name


class ErrorCode(StrEnum):
    """Stub of the library's stable error codes."""

    AUTH_ERROR = "auth_error"
    NETWORK_ERROR = "network_error"
    TIMEOUT = "timeout"
    VALIDATION_ERROR = "validation_error"
    CONFIG_ERROR = "config_error"
    PROVIDER_ERROR = "provider_error"
    RATE_LIMIT = "rate_limit"
    SERVICE_UNAVAILABLE = "service_unavailable"
    NOT_FOUND = "not_found"
    NOT_SUPPORTED = "not_supported"
    PROVIDER_REJECTED = "provider_rejected"
    PERMIT_NOT_FOUND = "permit_not_found"


class PyCityVisitorParkingError(Exception):
    """Stub base error carrying the library's safe metadata."""

    def __init__(
        self,
        message: str = "",
        *,
        error_code: str | None = None,
        detail: str | None = None,
    ) -> None:
        """Initialize the stub error like the library does."""
        super().__init__(message)
        self.error_code = error_code
        self.detail = detail


class AuthError(PyCityVisitorParkingError):
    """Stub auth error."""


class NetworkError(PyCityVisitorParkingError):
    """Stub network error."""


class TimeoutError(NetworkError):
    """Stub timeout error."""


class ProviderError(PyCityVisitorParkingError):
    """Stub provider error."""


class ValidationError(PyCityVisitorParkingError):
    """Stub validation error."""


class ConfigError(ValidationError):
    """Stub config error."""


class RateLimitError(ProviderError):
    """Stub rate limit error."""


class ServiceUnavailableError(ProviderError):
    """Stub service unavailable error."""


class NotFoundError(ProviderError):
    """Stub not found error."""


class Client:
    """Stub client for testing."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        """Initialize the stub client."""

    async def list_providers(self) -> list[ProviderInfo]:
        """Return a default provider list."""
        return [
            ProviderInfo(
                id="dvsportal",
                favorite_update_fields=(),
                reservation_update_fields=(),
            )
        ]

    async def get_provider(self, *_args: object, **_kwargs: object) -> Provider:
        """Return a stub provider."""
        return Provider()


@dataclass(frozen=True)
class ProviderInfo:
    """Stub provider info."""

    id: str
    favorite_update_fields: tuple[str, ...]
    reservation_update_fields: tuple[str, ...]


class Provider:
    """Stub provider for testing."""

    async def login(self, *_args: object, **_kwargs: object) -> None:
        """Stub login call."""

    async def get_permit(self) -> dict[str, object]:
        """Return a default permit."""
        return {"id": "permit", "paid_hours": []}

    async def list_permits(self) -> list[dict[str, object]]:
        """Return the single default permit."""
        return [await self.get_permit()]

    async def list_reservations(self) -> list[dict[str, object]]:
        """Return no reservations by default."""
        return []

    async def list_favorites(self) -> list[dict[str, object]]:
        """Return no favorites by default."""
        return []

    async def start_reservation(self, *_args: object, **_kwargs: object) -> None:
        """Stub start reservation."""

    async def update_reservation(self, *_args: object, **_kwargs: object) -> None:
        """Stub update reservation."""

    async def end_reservation(self, *_args: object, **_kwargs: object) -> None:
        """Stub end reservation."""

    async def add_favorite(self, *_args: object, **_kwargs: object) -> None:
        """Stub add favorite."""

    async def update_favorite(self, *_args: object, **_kwargs: object) -> None:
        """Stub update favorite."""

    async def remove_favorite(self, *_args: object, **_kwargs: object) -> None:
        """Stub remove favorite."""


module = cast("Any", ModuleType("pycityvisitorparking"))
module.AuthError = AuthError
module.NetworkError = NetworkError
module.ProviderError = ProviderError
module.ValidationError = ValidationError
module.ProviderInfo = ProviderInfo
module.Client = Client
module.RESERVATION_TARGET_SELECTION_FREE_INPUT = "free_input"
module.BALANCE_UNIT_MINUTE = "MINUTE"
module.BALANCE_UNIT_EURO = "EURO"
module.BALANCE_UNIT_TIMES = "TIMES"

exceptions_module = cast("Any", ModuleType("pycityvisitorparking.exceptions"))
exceptions_module.ErrorCode = ErrorCode
exceptions_module.PyCityVisitorParkingError = PyCityVisitorParkingError
exceptions_module.TimeoutError = TimeoutError
exceptions_module.AuthError = AuthError
exceptions_module.NetworkError = NetworkError
exceptions_module.ProviderError = ProviderError
exceptions_module.ValidationError = ValidationError
exceptions_module.ConfigError = ConfigError
exceptions_module.RateLimitError = RateLimitError
exceptions_module.ServiceUnavailableError = ServiceUnavailableError
exceptions_module.NotFoundError = NotFoundError

sys.modules.setdefault("pycityvisitorparking", module)
sys.modules.setdefault("pycityvisitorparking.exceptions", exceptions_module)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations for tests."""
    _ = enable_custom_integrations


@pytest.fixture
def pv_library() -> ModuleType:
    """Return the stubbed pycityvisitorparking module."""
    return module
