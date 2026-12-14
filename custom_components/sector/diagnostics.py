"""Diagnostics support for Sector."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics.util import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .client import SectorAlarmAPI
from .const import RUNTIME_DATA
from .coordinator import (
    DeviceRegistry,
    SectorDeviceDataUpdateCoordinator,
)

TO_REDACT = {
    "AuthorizationToken",
    "authorization_token",
    "authorizationtoken",
    "Authorization",
    "authorization",
    "auth_token",
    "session_token",
    "Bearer",
    "Cookie",
    "cookie",
    "Cookies",
    "cookies",
    "Set-Cookie",
    "AccessToken",
    "access_token",
    "Token",
    "token",
    "CellPhone",
    "cell_phone",
    "Email",
    "email",
    "Password",
    "password",
    "passwd",
    "Secret",
    "secret",
    "client_secret",
    "api_key",
    "PanelCode",
    "CustomerNo",
    "customer_no",
    "DefaultPanelId",
    "default_panel_id",
    "DeviceId",
    "device_id",
    "deviceid",
    "FirstName",
    "first_name",
    "Id",
    "id",
    "Key",
    "LastName",
    "last_name",
    "Name",
    "DisplayName",
    "display_name",
    "LegalOwnerName",
    "legal_owner_name",
    "PanelId",
    "panel_id",
    "panelid",
    "PersonId",
    "person_id",
    "RemoteControlSerialNumber",
    "remote_control_serial_number",
    "Serial",
    "serial",
    "SerialNo",
    "serialno",
    "SerialString",
    "serial_string",
    "serial_no",
    "serial_number",
    "User",
    "UserName",
    "UserId",
    "user_id",
    "username",
    "name",
    "Label",
    "formatted_event",
    "channel",
    "Channel",
    "user",
    "changed_by",
    "changed_by_channel",
    "last_locked_by",
    "last_locked_channel",
    "last_unlocked_by",
    "last_unlocked_channel",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for Sensibo config entry."""
    sector_api: SectorAlarmAPI = entry.runtime_data[RUNTIME_DATA.SECTOR_ALARM_API]
    coordinators: list[SectorDeviceDataUpdateCoordinator] = entry.runtime_data[
        RUNTIME_DATA.DEVICE_COORDINATORS
    ]

    if len(coordinators) == 0:
        return {}

    user_agent: str = sector_api.get_user_agent()
    request_metrics: dict[str, Any] = sector_api.get_request_metrics()
    device_registry: DeviceRegistry = coordinators[0].data["device_registry"]

    return {
        "user_agent": user_agent,
        "request_metrics": request_metrics,
        "devices": async_redact_data(
            list(device_registry.fetch_devices().values()), TO_REDACT
        ),
    }
