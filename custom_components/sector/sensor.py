"""Sensor platform for Sector Alarm integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from custom_components.sector.const import RUNTIME_DATA

from .coordinator import (
    DeviceRegistry,
    SectorAlarmConfigEntry,
    SectorDeviceDataUpdateCoordinator,
)
from .entity import SectorAlarmBaseEntity

_LOGGER = logging.getLogger(__name__)

SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(key="alarm_status", name="Alarm status"),
    SensorEntityDescription(key="lock_status", name="Lock status"),
    SensorEntityDescription(key="plug_status", name="Smart plug status"),
    SensorEntityDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SectorAlarmConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Sector Alarm sensors."""
    entities: list[SectorAlarmSensor] = []
    coordinators: list[SectorDeviceDataUpdateCoordinator] = entry.runtime_data[
        RUNTIME_DATA.DEVICE_COORDINATORS
    ]

    for coordinator in coordinators:
        device_registry: DeviceRegistry = coordinator.data.get(
            "device_registry", DeviceRegistry()
        )
        devices: dict[str, dict[str, Any]] = (
            device_registry.fetch_devices_by_coordinator(coordinator.name)
        )
        for serial_no, device in devices.items():
            device_name: str = device["name"]
            device_model = device["model"]
            for entity_model, entity in device.get("entities", {}).items():
                sensors = entity.get("sensors", {})

                for description in SENSOR_TYPES:
                    if description.key in sensors:
                        entities.append(
                            SectorAlarmSensor(
                                coordinator,
                                serial_no,
                                description,
                                device_name,
                                device_model,
                                entity_model,
                            )
                        )
                        _LOGGER.debug(
                            "Added %s sensor",
                            description.name or description.key,
                        )

    if entities:
        async_add_entities(entities)
    else:
        _LOGGER.debug("No sensor entities to add.")


class SectorAlarmSensor(
    SectorAlarmBaseEntity[SectorDeviceDataUpdateCoordinator], SensorEntity
):
    """Base class for a Sector Alarm sensor."""

    def __init__(
        self,
        coordinator: SectorDeviceDataUpdateCoordinator,
        serial_no: str,
        entity_description: SensorEntityDescription,
        device_name: str,
        device_model: str,
        entity_model: str,
    ) -> None:
        """Initialize the sensor with description and device info."""
        super().__init__(
            coordinator, serial_no, device_name, device_model, entity_model
        )
        self.entity_description = entity_description
        self._attr_unique_id = f"{serial_no}_{entity_description.key}"

    @property
    def native_value(self) -> float | str | None:
        """Return the sensor value."""
        entity = self.entity_data or {}
        sensors: dict[str, Any] = entity.get("sensors", {})
        value = sensors.get(self.entity_description.key)
        if self.entity_description.key == "alarm_status":
            return {
                0: "unknown",
                1: "disarmed",
                2: "armed_home",
                3: "armed_away",
            }.get(value, "unknown")
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose latest read-only alarm or lock event details."""
        attributes = super().extra_state_attributes
        entity = self.entity_data or {}
        if self.entity_description.key == "alarm_status":
            keys = ("changed_by", "changed_by_channel", "changed_by_time")
        elif self.entity_description.key == "lock_status":
            keys = (
                "last_locked_by",
                "last_locked_channel",
                "last_locked_time",
                "last_unlocked_by",
                "last_unlocked_channel",
                "last_unlocked_time",
            )
        else:
            return attributes
        attributes.update({key: entity.get(key) for key in keys})
        return attributes
