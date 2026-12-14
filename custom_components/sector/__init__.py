"""Sector Alarm integration for Home Assistant."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import voluptuous as vol
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.sector.endpoints import DataEndpointType

from .client import AsyncTokenProvider, SectorAlarmAPI
from .const import (
    CONF_DURATION,
    CONF_PANEL_ID,
    DATA_FAST_POLLING_COORDINATORS,
    DOMAIN,
    FAST_POLLING_DEFAULT_DURATION,
    PLATFORMS,
    RUNTIME_DATA,
    SERVICE_ENABLE_FAST_POLLING,
)
from .coordinator import (
    DeviceRegistry,
    SectorAlarmConfigEntry,
    SectorDeviceDataUpdateCoordinator,
    SectorPanelInfoDataUpdateCoordinator,
)

_LOGGER = logging.getLogger(__name__)

FAST_POLLING_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_DURATION, default=FAST_POLLING_DEFAULT_DURATION): vol.All(
            vol.Coerce(int), vol.Range(min=1)
        )
    }
)


async def _async_enable_fast_polling(call: ServiceCall) -> None:
    coordinators = call.hass.data.get(DATA_FAST_POLLING_COORDINATORS, {})
    await asyncio.gather(
        *(
            coordinator.async_enable_fast_polling(call.data[CONF_DURATION])
            for coordinator in tuple(coordinators.values())
        )
    )


@callback
def _async_register_fast_polling_service(
    hass: HomeAssistant,
    entry: SectorAlarmConfigEntry,
    coordinator: SectorDeviceDataUpdateCoordinator,
) -> None:
    coordinators = hass.data.setdefault(DATA_FAST_POLLING_COORDINATORS, {})
    coordinators[entry.entry_id] = coordinator
    if not hass.services.has_service(DOMAIN, SERVICE_ENABLE_FAST_POLLING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_ENABLE_FAST_POLLING,
            _async_enable_fast_polling,
            schema=FAST_POLLING_SERVICE_SCHEMA,
        )


@callback
def _async_unregister_fast_polling_service(
    hass: HomeAssistant, entry_id: str
) -> None:
    coordinators = hass.data.get(DATA_FAST_POLLING_COORDINATORS)
    if coordinators is None:
        return

    coordinators.pop(entry_id, None)
    if coordinators:
        return

    hass.data.pop(DATA_FAST_POLLING_COORDINATORS, None)
    if hass.services.has_service(DOMAIN, SERVICE_ENABLE_FAST_POLLING):
        hass.services.async_remove(DOMAIN, SERVICE_ENABLE_FAST_POLLING)


async def async_migrate_entry(
    hass: HomeAssistant, entry: SectorAlarmConfigEntry
) -> bool:
    """Migrate old name-based event IDs to serial-based IDs."""
    if entry.version == 2:
        return True
    if entry.version != 1:
        return False

    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    @callback
    def migrate_event_unique_id(
        entity_entry: er.RegistryEntry,
    ) -> dict[str, str] | None:
        """Return a safe unique ID update for a Sector event entity."""
        if entity_entry.domain != "event" or entity_entry.platform != DOMAIN:
            return None
        if not entity_entry.unique_id.endswith("_event") or not entity_entry.device_id:
            return None

        device = device_registry.async_get(entity_entry.device_id)
        if device is None:
            return None

        sector_identifiers = {
            identifier
            for identifier_domain, identifier in device.identifiers
            if identifier_domain == DOMAIN
        }
        if len(sector_identifiers) != 1:
            _LOGGER.warning(
                "Skipping event entity ID migration because its device mapping is ambiguous"
            )
            return None

        serial = next(iter(sector_identifiers))
        if not isinstance(serial, str) or not serial:
            return None

        new_unique_id = f"{serial}_event"
        if new_unique_id == entity_entry.unique_id:
            return None

        conflicting_entity_id = entity_registry.async_get_entity_id(
            "event", DOMAIN, new_unique_id
        )
        if conflicting_entity_id is not None:
            _LOGGER.warning(
                "Skipping event entity ID migration because the target ID is already registered"
            )
            return None

        return {"new_unique_id": new_unique_id}

    await er.async_migrate_entries(hass, entry.entry_id, migrate_event_unique_id)
    hass.config_entries.async_update_entry(entry, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SectorAlarmConfigEntry) -> bool:
    """Set up Sector Alarm from a config entry."""
    client_session = async_get_clientsession(hass)
    sector_api = SectorAlarmAPI(
        client_session=client_session,
        panel_id=entry.data[CONF_PANEL_ID],
        token_provider=AsyncTokenProvider(
            client_session=client_session,
            email=entry.data[CONF_EMAIL],
            password=entry.data[CONF_PASSWORD],
        ),
    )

    panel_info_coordinator = SectorPanelInfoDataUpdateCoordinator(
        hass, entry, sector_api
    )

    device_registry = DeviceRegistry()
    alarm_panel_device_coordinator = SectorDeviceDataUpdateCoordinator(
        hass=hass,
        entry=entry,
        sector_api=sector_api,
        panel_info_coordinator=panel_info_coordinator,
        device_registry=device_registry,
        coordinator_name="SectorAlarmPanelDeviceDataUpdateCoordinator",
        mandatory_endpoints={DataEndpointType.PANEL_STATUS},
        update_interval=timedelta(seconds=60),
    )
    door_lock_device_coordinator = SectorDeviceDataUpdateCoordinator(
        hass=hass,
        entry=entry,
        sector_api=sector_api,
        panel_info_coordinator=panel_info_coordinator,
        device_registry=device_registry,
        coordinator_name="SectorDoorLockDeviceDataUpdateCoordinator",
        optional_endpoints={DataEndpointType.LOCK_STATUS, DataEndpointType.LOGS},
        update_interval=timedelta(seconds=60),
    )
    smart_plug_device_coordinator = SectorDeviceDataUpdateCoordinator(
        hass=hass,
        entry=entry,
        sector_api=sector_api,
        panel_info_coordinator=panel_info_coordinator,
        device_registry=device_registry,
        coordinator_name="SectorSmartPlugDeviceDataUpdateCoordinator",
        optional_endpoints={DataEndpointType.SMART_PLUG_STATUS},
        update_interval=timedelta(seconds=60),
    )
    action_device_coordinator = SectorDeviceDataUpdateCoordinator(
        hass=hass,
        entry=entry,
        sector_api=sector_api,
        panel_info_coordinator=panel_info_coordinator,
        device_registry=device_registry,
        coordinator_name="SectorActionDeviceDataUpdateCoordinator",
        optional_endpoints={
            DataEndpointType.DOOR_AND_WINDOW,
            DataEndpointType.SMOKE_DETECTOR,
            DataEndpointType.LEAKAGE_DETECTOR,
            # DataEndpointType.CAMERAS, <-- broken, do not enable
        },
        update_interval=timedelta(seconds=60),
    )
    sensor_device_coordinators = SectorDeviceDataUpdateCoordinator(
        hass=hass,
        entry=entry,
        sector_api=sector_api,
        panel_info_coordinator=panel_info_coordinator,
        device_registry=device_registry,
        coordinator_name="SectorSensorDeviceDataUpdateCoordinator",
        optional_endpoints={
            DataEndpointType.HUMIDITY,
            DataEndpointType.TEMPERATURE,
            DataEndpointType.TEMPERATURE_LEGACY,
        },
        update_interval=timedelta(minutes=15),
    )

    await panel_info_coordinator.async_config_entry_first_refresh()
    await alarm_panel_device_coordinator.async_config_entry_first_refresh()
    await door_lock_device_coordinator.async_config_entry_first_refresh()
    await smart_plug_device_coordinator.async_config_entry_first_refresh()
    await action_device_coordinator.async_config_entry_first_refresh()
    await sensor_device_coordinators.async_config_entry_first_refresh()

    entry.runtime_data = {
        RUNTIME_DATA.SECTOR_ALARM_API: sector_api,
        RUNTIME_DATA.DEVICE_COORDINATORS: [
            alarm_panel_device_coordinator,
            door_lock_device_coordinator,
            smart_plug_device_coordinator,
            action_device_coordinator,
            sensor_device_coordinators,
        ],
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_fast_polling_service(hass, entry, door_lock_device_coordinator)

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SectorAlarmConfigEntry
) -> bool:
    """Unload a Sector Alarm config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator = hass.data.get(DATA_FAST_POLLING_COORDINATORS, {}).get(
            entry.entry_id
        )
        if coordinator is not None:
            coordinator.cancel_fast_polling()
        _async_unregister_fast_polling_service(hass, entry.entry_id)
    return unloaded
