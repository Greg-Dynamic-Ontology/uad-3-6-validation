"""Read service credentials once for each application lifespan."""

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import sqlite3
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
    _local_store: Path | None = field(default=None, repr=False)

    def run_local_operation(self, *, actor, operation, target, store, dispatch):
        """Guard a trusted server callback before credentials or jobs are accessed.

        The service supplies its identity and callback, never the browser.
        The deployment and audit destination are fixed at startup.
        """
        from app.adapters.customer_validation_store import CustomerValidationStore

        source = self.get("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower()
        environments = ("qa", "production")
        actors = ("service:qa_runtime", "service:scheduled_recovery")
        operations = ("credentials", "recovery")
        if (source in environments and target == source
                and actor in actors and operation in operations
                and (actor != "service:qa_runtime" or source == "qa")
                and self._local_store is not None and store.path == self._local_store):
            return dispatch()

        # Never log arbitrary request fields or write to the requested target.
        if self._local_store is None:
            raise PermissionError("Service access denied: local audit unavailable.")
        try:
            with CustomerValidationStore(self._local_store).connection() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS service_access_denials (
                    event_id INTEGER PRIMARY KEY, effective_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    actor_id TEXT NOT NULL, source_environment TEXT NOT NULL,
                    target_environment TEXT NOT NULL, operation TEXT NOT NULL)""")
                db.execute("""INSERT INTO service_access_denials
                    (actor_id, source_environment, target_environment, operation)
                    VALUES (?, ?, ?, ?)""", (
                    actor if actor in actors else "unknown",
                    source if source in environments else "unknown",
                    target if target in environments else "unknown",
                    operation if operation in operations else "unknown",
                ))
        except (sqlite3.Error, OSError):
            raise PermissionError("Service access denied: local audit unavailable.") from None
        raise PermissionError("Service access denied.")

    def __repr__(self) -> str:
        """Show supplied setting names without reading any values."""
        fields = ", ".join(f"{name}=********" for name in self._values)
        return f"ServiceCredentials({fields})"

    def get(self, name: str, default=None):
        return self._values.get(name, default)

    def __getitem__(self, name: str) -> str:
        return self._values[name]


_EMPTY = ServiceCredentials(MappingProxyType({}))


def load_storage_settings() -> dict[str, str]:
    """Limit preflight to the deployment and storage configuration."""
    names = (
        "UAD_DEPLOYMENT_ENVIRONMENT", "UAD_RAILWAY_STORAGE_INVENTORY",
        "RAILWAY_ENVIRONMENT_ID", "RAILWAY_PROJECT_ID",
        "UAD_GRAPHDB_REPOSITORY_URL", "UAD_CUSTOMER_STORE",
    )
    return {name: os.environ[name] for name in names if name in os.environ}


def load_service_credentials(*, provider_configured: bool) -> ServiceCredentials:
    values = {}
    for name in WORKOS_SETTINGS + PAYMENT_SETTINGS + (
        "UAD_DEPLOYMENT_ENVIRONMENT",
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
    path = os.environ.get("UAD_CUSTOMER_STORE")
    local_store = Path(path).expanduser().resolve() if path else None
    return ServiceCredentials(MappingProxyType(values), local_store)


def credentials_for(request: Request) -> ServiceCredentials:
    # Without ASGI startup there are no approved settings for this request.
    return getattr(request.state, "service_credentials", _EMPTY)
