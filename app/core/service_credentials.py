"""Read service credentials once for each application lifespan."""

from dataclasses import dataclass, field
import logging
import os
from types import MappingProxyType
from typing import Mapping

from starlette.requests import Request


WORKOS_SETTINGS = (
    "WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD", "WORKOS_REDIRECT_URI",
)
PAYMENT_ENVIRONMENT_SETTING = "UAD_PAYMENT_ENVIRONMENT"
MERCHANT_SETTING = "UAD_PAYMENT_MERCHANT_ACCOUNT_ID"
PAYMENT_KEY = "UAD_PAYMENT_PROVIDER_API_KEY"
SIGNING_SECRET = "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"
PAYMENT_SETTINGS = (PAYMENT_ENVIRONMENT_SETTING, MERCHANT_SETTING, PAYMENT_KEY, SIGNING_SECRET)

SECRET_SETTINGS = frozenset({
    "WORKOS_API_KEY", "WORKOS_COOKIE_PASSWORD", PAYMENT_KEY, SIGNING_SECRET,
})


@dataclass(frozen=True, slots=True)
class ServiceCredentials:
    _values: Mapping[str, str] = field(repr=False)

    def __repr__(self) -> str:
        """Show supplied setting names without reading any values."""
        fields = ", ".join(f"{name}=********" for name in self._values)
        return f"ServiceCredentials({fields})"

    def get(self, name: str, default=None):
        return self._values.get(name, default)

    def __getitem__(self, name: str) -> str:
        return self._values[name]


_EMPTY = ServiceCredentials(MappingProxyType({}))


def load_service_credentials(*, provider_configured: bool) -> ServiceCredentials:
    values = {}
    for name in WORKOS_SETTINGS + PAYMENT_SETTINGS + (
        "UAD_PAYMENT_PROVIDER", "UAD_PAYMENT_PRICE_MAP", "UAD_PAYMENT_SUCCESS_URL", "UAD_PAYMENT_CANCEL_URL",
    ):
        # Consume secrets before diagnostics, dependency checks or child processes.
        # Keep identifiers available to the rest of the hosting environment.
        if name in SECRET_SETTINGS:
            value = os.environ.pop(name, None)
        else:
            value = os.environ.get(name)
        if value is not None:
            values[name] = value
    required = WORKOS_SETTINGS
    if provider_configured or any(key in values for key in PAYMENT_SETTINGS):
        required += PAYMENT_SETTINGS
    for name in required:
        if not values.get(name, "").strip():
            logging.getLogger("uvicorn.error").warning(
                "Missing required setting %s. Dependent operations are unavailable.", name
            )
    return ServiceCredentials(MappingProxyType(values))


def credentials_for(request: Request) -> ServiceCredentials:
    # Without ASGI startup there are no approved settings for this request.
    return getattr(request.state, "service_credentials", _EMPTY)
