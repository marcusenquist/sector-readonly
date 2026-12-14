"""Sector Alarm coordinator."""

import copy
import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.recorder import history
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api_model import (
    HouseCheck,
    Lock,
    PanelInfo,
    PanelStatus,
    SmartPlug,
    Temperature,
)
from .client import (
    ApiError,
    APIResponse,
    AuthenticationError,
    LoginError,
    SectorAlarmAPI,
)
from .const import CONF_PANEL_ID, FAST_POLLING_INTERVAL, RUNTIME_DATA
from .endpoints import (
    DataEndpointType,
)

_LOGGER = logging.getLogger(__name__)

# Make sure the SectorAlarmConfigEntry type is present
type SectorAlarmConfigEntry = ConfigEntry[
    dict[
        RUNTIME_DATA,
        Any,
    ]
]


class DeviceRegistry:
    def __init__(self) -> None:
        self._devices: dict[str, Any] = {}

    def register_device(self, device: dict[str, Any]):
        serial_no = device["serial_no"]
        new_entities = (
            self._devices.get(serial_no, {}).get("entities", {})
        ) | device.get("entities", {})
        new_device = copy.deepcopy(device)
        new_device["entities"] = new_entities
        self._devices[serial_no] = new_device

    def fetch_device(self, serial: str) -> dict[str, Any]:
        device = self._devices.get(serial)
        return copy.deepcopy(device) if device else {}

    def fetch_devices(self) -> dict[str, Any]:
        return copy.deepcopy(self._devices)

    def fetch_devices_by_coordinator(self, coordinator_name: str) -> dict[str, Any]:
        devices: dict[str, Any] = copy.deepcopy(self._devices)

        for device in devices.values():
            coordinator_entities = {}
            for entity_model, entity in device.get("entities", {}).items():
                if coordinator_name == entity.get("coordinator_name"):
                    coordinator_entities[entity_model] = entity
            device["entities"] = coordinator_entities

        return devices

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DeviceRegistry):
            return NotImplemented
        return self._devices == other._devices

    def __repr__(self) -> str:
        return f"DeviceRegistry(devices={self._devices})"


class SectorBaseDataUpdateCoordinator(DataUpdateCoordinator):
    """Base class for Sector Alarm Data Update Coordinators."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SectorAlarmConfigEntry,
        sector_api: SectorAlarmAPI,
        name: str,
        update_interval: timedelta,
    ) -> None:
        self._hass = hass
        self.sector_api = sector_api
        self.panel_id = config_entry.data[CONF_PANEL_ID]
        self._update_error_counter: int = 0
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name=name,
            update_interval=update_interval,
        )

    def _increment_update_error_counter(self):
        self._update_error_counter += 1

    def _reset_update_error_counter(self):
        self._update_error_counter = 0

    def is_healthy(self) -> bool:
        """Determine if the coordinator is healthy based on error count."""
        return self._update_error_counter < 3


class SectorPanelInfoDataUpdateCoordinator(SectorBaseDataUpdateCoordinator):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: SectorAlarmConfigEntry,
        sector_api: SectorAlarmAPI,
    ) -> None:
        super().__init__(
            hass=hass,
            config_entry=entry,
            sector_api=sector_api,
            name="SectorPanelInfoDataUpdateCoordinator",
            update_interval=timedelta(minutes=5),
        )

    async def _async_setup(self):
        await self._fetch_data()

    async def _async_update_data(self) -> dict[str, Any]:
        return await self._fetch_data()

    async def _fetch_data(self) -> dict[str, Any]:
        try:
            response = await self.sector_api.get_panel_info()
            if not response.is_ok():
                raise UpdateFailed(
                    f"Failed to retrieve panel information (HTTP {response.response_code})"
                )
            if not response.is_json():
                raise UpdateFailed(
                    "Failed to retrieve panel information (response was not JSON)"
                )
            panel_info: PanelInfo = response.response_data
            if panel_info is None:
                raise UpdateFailed(
                    f"Failed to retrieve panel information for panel '{self.panel_id}' (no data returned from API)"
                )

            self._reset_update_error_counter()
            return {"panel_info": panel_info}

        except LoginError as error:
            self._increment_update_error_counter()
            raise ConfigEntryAuthFailed from error
        except AuthenticationError as error:
            self._increment_update_error_counter()
            raise UpdateFailed(str(error)) from error
        except ApiError as error:
            self._increment_update_error_counter()
            raise UpdateFailed(str(error)) from error


class SectorDeviceDataUpdateCoordinator(SectorBaseDataUpdateCoordinator):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: SectorAlarmConfigEntry,
        sector_api: SectorAlarmAPI,
        panel_info_coordinator: SectorPanelInfoDataUpdateCoordinator,
        device_registry: DeviceRegistry,
        coordinator_name: str,
        optional_endpoints: set[DataEndpointType] = set(),
        mandatory_endpoints: set[DataEndpointType] = set(),
        update_interval: timedelta = timedelta(seconds=60),
    ) -> None:
        super().__init__(
            hass=hass,
            sector_api=sector_api,
            config_entry=entry,
            name=coordinator_name,
            update_interval=update_interval,
        )
        self._panel_info_coordinator = panel_info_coordinator
        self._panel_info_coordinator.async_add_listener(self._handle_parent_update)
        self._data_endpoints: set[DataEndpointType] = set()
        self._event_logs: dict[str, Any] = {}
        self._optional_endpoints = optional_endpoints.copy()
        self._mandatory_endpoints = mandatory_endpoints.copy()
        self._device_registry = device_registry
        self._device_proccessor = _DeviceProcessor(self._hass, self.panel_id, self.name)
        self._normal_update_interval = update_interval
        self._fast_polling_active = False
        self._fast_polling_expiry_unsub = None

    async def async_enable_fast_polling(self, duration: int) -> None:
        if duration < 1:
            raise ValueError("Fast polling duration must be at least one second")

        was_active = self._fast_polling_active
        self._fast_polling_active = True
        if self._fast_polling_expiry_unsub is not None:
            self._fast_polling_expiry_unsub()
        self._fast_polling_expiry_unsub = async_call_later(
            self.hass, duration, self._async_end_fast_polling
        )

        if not was_active:
            self.update_interval = FAST_POLLING_INTERVAL
            await self.async_refresh()

    async def _async_end_fast_polling(self, _now) -> None:
        self._fast_polling_expiry_unsub = None
        if not self._fast_polling_active:
            return

        self._fast_polling_active = False
        self.update_interval = self._normal_update_interval
        await self.async_refresh()

    @callback
    def cancel_fast_polling(self) -> None:
        if self._fast_polling_expiry_unsub is not None:
            self._fast_polling_expiry_unsub()
            self._fast_polling_expiry_unsub = None
        self._fast_polling_active = False
        self.update_interval = self._normal_update_interval

    @callback
    def _handle_parent_update(self):
        # currently does nothing
        pass

    async def _async_setup(self):
        try:
            panel_info: PanelInfo = self._panel_info_coordinator.data["panel_info"]
            if panel_info is None:
                raise UpdateFailed(
                    f"Failed to retrieve panel information for panel '{self.panel_id}' (no data returned from coordinator)"
                )

            is_legacy: bool = "UseLegacyHomeScreen" in panel_info.get(
                "Capabilities", []
            )

            locks: list[Lock] = panel_info.get("Locks", {})
            plugs: list[SmartPlug] = panel_info.get("Smartplugs", {})
            temperatures_legacy: list[Temperature] = panel_info.get("Temperatures", {})

            discard_list: list[DataEndpointType] = []
            if locks.__len__() == 0:
                discard_list.append(DataEndpointType.LOCK_STATUS)
            if plugs.__len__() == 0:
                discard_list.append(DataEndpointType.SMART_PLUG_STATUS)
            if not is_legacy or temperatures_legacy.__len__() == 0:
                discard_list.append(DataEndpointType.TEMPERATURE_LEGACY)

            # Legacy do not support HouseCheck devices
            if is_legacy:
                discard_list.extend(
                    endpoint
                    for endpoint in self._optional_endpoints
                    if endpoint._is_house_check_endpoint
                )

            for unsupported in discard_list:
                self._optional_endpoints.discard(unsupported)

            # Scan and build supported endpoints from non-panel-info endpoints
            api_data: dict[
                DataEndpointType, APIResponse
            ] = await self.sector_api.retrieve_all_data(self._optional_endpoints)
            for endpoint_type, response in api_data.items():
                if not endpoint_type.is_house_check_endpoint:
                    continue
                if response.response_code == 404:
                    discard_list.append(endpoint_type)
                elif response.response_code == 400:
                    discard_list.append(endpoint_type)
                    _LOGGER.error(
                        "API request for %s failed with HTTP BAD_REQUEST(400); ignoring endpoint",
                        endpoint_type,
                    )
                elif not response.is_ok() or not response.is_json():
                    raise UpdateFailed(
                        f"Failed to fetch data from {endpoint_type} (HTTP {response.response_code})"
                    )

            for unsupported in discard_list:
                self._optional_endpoints.discard(unsupported)
                api_data.pop(unsupported, None)

            self._data_endpoints = self._mandatory_endpoints | self._optional_endpoints
            _LOGGER.debug("Supported endpoint types: %s", self._data_endpoints)

            # Process devices
            devices = self._device_proccessor.process_devices(
                panel_info, api_data, self._device_registry.fetch_devices()
            )
            self._event_logs = await self._device_proccessor.process_event_logs(
                api_data, devices
            )
            for device in devices.values():
                self._device_registry.register_device(device)

            self.data = {
                "device_registry": self._device_registry,
                "logs": self._event_logs,
            }
        except LoginError as error:
            raise ConfigEntryAuthFailed from error
        except AuthenticationError as error:
            raise UpdateFailed(str(error)) from error
        except ApiError as error:
            raise UpdateFailed(str(error)) from error

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            registered_devices: dict[str, Any] = self._device_registry.fetch_devices()
            panel_info: PanelInfo = self._panel_info_coordinator.data["panel_info"]
            if panel_info is None:
                raise UpdateFailed(
                    f"Failed to retrieve panel information for panel '{self.panel_id}' (no data returned from coordinator)"
                )

            api_data: dict[
                DataEndpointType, APIResponse
            ] = await self.sector_api.retrieve_all_data(self._data_endpoints)

            # Process devices
            devices = self._device_proccessor.process_devices(
                panel_info, api_data, registered_devices
            )

            # Process logs for event handling
            self._event_logs = await self._device_proccessor.process_event_logs(
                api_data, devices
            )

            self._reset_update_error_counter()
            for device in devices.values():
                self._device_registry.register_device(device)
            return {
                "device_registry": self._device_registry,
                "logs": self._event_logs,
            }

        except LoginError as error:
            self._increment_update_error_counter()
            raise ConfigEntryAuthFailed from error
        except AuthenticationError as error:
            self._increment_update_error_counter()
            raise UpdateFailed(str(error)) from error
        except ApiError as error:
            self._increment_update_error_counter()
            raise UpdateFailed(str(error)) from error

    def get_device_info(self, serial: str) -> dict[str, Any] | None:
        """Fetch device information by serial number from the registry."""
        device_registry: DeviceRegistry | None = (self.data or {}).get(
            "device_registry"
        )
        if device_registry is None:
            return None

        device = device_registry.fetch_device(serial)
        if not device:
            return None

        return {
            "name": device.get("name", "Unknown Device"),
            "model": device.get("model", "Unknown Model"),
        }

    async def get_last_event_timestamp(self, device_name):
        """Get last event timestamp for a device."""
        entity_id = f"event.{device_name}_event_log"
        end_time = datetime.now(dt_util.UTC)
        start_time = end_time - timedelta(days=1)

        history_data = await get_instance(self.hass).async_add_executor_job(
            history.state_changes_during_period,
            self.hass,
            start_time,
            end_time,
            entity_id,
        )

        if history_data.get(entity_id):
            latest_state = history_data[entity_id][-1]
            return datetime.fromisoformat(latest_state.last_changed.isoformat())

        return None

    def get_processed_events(self) -> dict:
        """Return processed event logs grouped by device."""
        return self._event_logs


class _DeviceProcessor:
    def __init__(
        self,
        hass: HomeAssistant,
        panel_id: str,
        coordinator_name: str,
    ) -> None:
        self._hass = hass
        self._panel_id = panel_id
        self._coordinator_name = coordinator_name

    def _count_failed_entity(
        self, endpoint_type: DataEndpointType, devices: dict[str, Any]
    ):
        """Increment the failed_update_count counter for devices of a specific type."""
        for device in devices.values():
            for entity_model, entity in device.get("entities", {}).items():
                if entity_model == endpoint_type.value:
                    fail_count: int = entity.get("failed_update_count", 0)
                    entity["failed_update_count"] = fail_count + 1

    def process_devices(
        self,
        panel_info: PanelInfo,
        api_data: dict[DataEndpointType, APIResponse],
        devices: dict[str, Any],
    ) -> dict[str, Any]:
        """Process device data from the API, including humidity, closed, and alarm sensors."""
        proccess_time = datetime.now(tz=dt_util.UTC)
        for endpoint_type, endpoint_data in api_data.items():
            # Skip logs processing here
            if endpoint_type in [DataEndpointType.LOGS]:
                continue

            _LOGGER.debug("Processing category: %s", endpoint_type)

            if not endpoint_data.is_ok():
                _LOGGER.warning(
                    "Unable to process data for category '%s' due to HTTP %s",
                    endpoint_type,
                    endpoint_data.response_code,
                )
                self._count_failed_entity(endpoint_type, devices)
                continue

            if not endpoint_data.is_json():
                _LOGGER.warning(
                    "Unable to process data for category '%s': response was not JSON",
                    endpoint_type,
                )
                self._count_failed_entity(endpoint_type, devices)
                continue

            response_data = endpoint_data.response_data
            if endpoint_type == DataEndpointType.PANEL_STATUS:
                self.process_alarm_panel(
                    endpoint_type, panel_info, response_data, proccess_time, devices
                )
            elif endpoint_type == DataEndpointType.LOCK_STATUS:
                self.process_locks(
                    endpoint_type, panel_info, response_data, proccess_time, devices
                )
            elif endpoint_type == DataEndpointType.SMART_PLUG_STATUS:
                self.process_smart_plugs(
                    endpoint_type, response_data, proccess_time, devices
                )
            elif endpoint_type == DataEndpointType.TEMPERATURE_LEGACY:
                self.process_legacy_temperatures(
                    endpoint_type, response_data, proccess_time, devices
                )
            else:
                self.process_housecheck_devices(
                    endpoint_type, response_data, proccess_time, devices
                )

        return devices

    def process_alarm_panel(
        self,
        endpoint_type: DataEndpointType,
        panel_info: PanelInfo,
        panel_status_data: PanelStatus,
        proccess_time: datetime,
        devices: dict,
    ) -> None:
        """Process alarm panel status data and add to devices registry."""
        serial_no = self._panel_id

        entity = {
            "name": "Alarm Control Panel",
            "sensors": {
                "online": panel_status_data.get("IsOnline"),
                "alarm_status": panel_status_data.get("Status"),
            },
            "model": f"{endpoint_type.value}",
            "coordinator_name": self._coordinator_name,
            "last_updated": proccess_time.isoformat(),
        }

        previous_device = devices.get(serial_no, {})
        previous_entity = previous_device.get("entities", {}).get(
            endpoint_type.value, {}
        )
        for key in ("changed_by", "changed_by_channel", "changed_by_time"):
            if key in previous_entity:
                entity[key] = previous_entity[key]

        devices[serial_no] = {
            "name": "Alarm Control Panel",
            "serial_no": serial_no,
            "model": f"{endpoint_type.value}",
            "entities": {endpoint_type.value: entity},
        }
        _LOGGER.debug("Processed alarm panel status")

    def process_legacy_temperatures(
        self,
        endpoint_type: DataEndpointType,
        temps_data: list[Temperature],
        proccess_time: datetime,
        devices: dict,
    ) -> None:
        """Process legacy temperatures"""
        for temp in temps_data:
            serial_no = temp.get("SerialNo") or temp.get("Serial")
            if not serial_no:
                _LOGGER.warning("Temperature sensor is missing its serial number")
                continue

            entity = {
                "name": temp.get("Label"),
                "sensors": {
                    "temperature": temp.get("Temperature"),
                },
                "model": f"{endpoint_type.value}",
                "coordinator_name": self._coordinator_name,
                "last_updated": proccess_time.isoformat(),
            }

            existing_device = devices.get(serial_no)
            if not existing_device or endpoint_type._is_device:
                existing_entities = (
                    existing_device["entities"] if existing_device else {}
                )
                existing_entities[endpoint_type.value] = entity
                devices[serial_no] = {
                    "name": temp.get("Label"),
                    "serial_no": serial_no,
                    "model": f"{endpoint_type.value}",
                    "entities": existing_entities,
                }
            else:
                existing_device["entities"][endpoint_type.value] = entity
                devices[serial_no] = existing_device

            _LOGGER.debug("Processed temperature sensor")

    def process_smart_plugs(
        self,
        endpoint_type: DataEndpointType,
        smart_plug_data: list[SmartPlug],
        proccess_time: datetime,
        devices: dict,
    ) -> None:
        """Process smart plugs data and add to devices dictionary."""
        for smart_plug in smart_plug_data:
            serial_no = smart_plug.get("SerialNo") or smart_plug.get("Serial")
            plug_id = smart_plug.get("Id")
            if not serial_no or not plug_id:
                _LOGGER.warning("Smart plug is missing its serial number or ID")
                continue

            entity = {
                "name": smart_plug.get("Label"),
                "id": plug_id,
                "sensors": {"plug_status": smart_plug.get("Status")},
                "model": f"{endpoint_type.value}",
                "coordinator_name": self._coordinator_name,
                "last_updated": proccess_time.isoformat(),
            }

            existing_device = devices.get(serial_no)
            if not existing_device or endpoint_type._is_device:
                existing_entities = (
                    existing_device["entities"] if existing_device else {}
                )
                existing_entities[endpoint_type.value] = entity
                devices[serial_no] = {
                    "name": smart_plug.get("Label"),
                    "serial_no": serial_no,
                    "model": f"{endpoint_type.value}",
                    "entities": existing_entities,
                }
            else:
                existing_device["entities"][endpoint_type.value] = entity
                devices[serial_no] = existing_device

            _LOGGER.debug("Processed smart plug status")

    def process_locks(
        self,
        endpoint_type: DataEndpointType,
        panel_info: PanelInfo,
        locks_data: list[Lock],
        proccess_time: datetime,
        devices: dict,
    ) -> None:
        """Process lock data and add to devices dictionary."""
        for lock in locks_data:
            serial_no = lock.get("SerialNo") or lock.get("Serial")
            if not serial_no:
                _LOGGER.warning("Lock is missing its serial number")
                continue

            name = lock.get("Label")
            lock_status = lock.get("Status")
            low_battery = lock.get("BatteryLow")

            entity = {
                "name": name,
                "sensors": {
                    "lock_status": lock_status,
                    **({"low_battery": low_battery} if low_battery is not None else {}),
                },
                "model": f"{endpoint_type.value}",
                "coordinator_name": self._coordinator_name,
                "last_updated": proccess_time.isoformat(),
            }

            previous_entity = (
                devices.get(serial_no, {})
                .get("entities", {})
                .get(endpoint_type.value, {})
            )
            for key in (
                "last_locked_by",
                "last_locked_channel",
                "last_locked_time",
                "last_unlocked_by",
                "last_unlocked_channel",
                "last_unlocked_time",
            ):
                if key in previous_entity:
                    entity[key] = previous_entity[key]

            existing_device = devices.get(serial_no)
            if not existing_device or endpoint_type._is_device:
                existing_entities = (
                    existing_device["entities"] if existing_device else {}
                )
                existing_entities[endpoint_type.value] = entity
                devices[serial_no] = {
                    "name": name,
                    "serial_no": serial_no,
                    "model": f"{endpoint_type.value}",
                    "entities": existing_entities,
                }
            else:
                existing_device["entities"][endpoint_type.value] = entity
                devices[serial_no] = existing_device

            _LOGGER.debug("Processed lock status")

    def process_housecheck_devices(
        self,
        endpoint_type: DataEndpointType,
        category_data: HouseCheck,
        proccess_time: datetime,
        devices: dict,
    ) -> None:
        """Process devices within a specific category and add them to devices dictionary."""
        if "Floors" in category_data:
            for floor in category_data.get("Floors", []):
                for room in floor.get("Rooms", []):
                    for device in room.get("Devices", []):
                        self._process_housecheck_device(
                            endpoint_type,
                            device,  # type: ignore
                            proccess_time,
                            devices,
                        )
        # Components are the device entity (children)
        elif "Sections" in category_data:
            for section in category_data.get("Sections", []):
                for place in section.get("Places", []):
                    for component in place.get("Components", []):
                        self._process_housecheck_device(
                            endpoint_type,
                            component,  # type: ignore
                            proccess_time,
                            devices,
                        )
        else:
            _LOGGER.debug("Category %s does not contain Sections", endpoint_type)

    def _process_housecheck_device(
        self,
        endpoint_type: DataEndpointType,
        device_data: dict[Any, Any],
        proccess_time: datetime,
        devices: dict,
    ):
        serial_no = (
            device_data.get("SerialNo")
            or device_data.get("SerialString")
            or device_data.get("Serial")
        )

        if serial_no is None:
            _LOGGER.warning("Device data is missing a serial number")
            return

        sensors = {}
        closed = device_data.get("Closed")
        if closed is not None:
            sensors["closed"] = closed

        low_battery = device_data.get("LowBattery")
        if low_battery is not None:
            sensors["low_battery"] = low_battery

        battery_low = device_data.get("BatteryLow")
        if battery_low is not None:
            sensors["low_battery"] = battery_low

        alarm = device_data.get("Alarm")
        if alarm is not None:
            sensors["alarm"] = alarm

        temperature = device_data.get("Temperature")
        if temperature is not None:
            sensors["temperature"] = temperature

        humidity = device_data.get("Humidity")
        if humidity is not None:
            sensors["humidity"] = humidity

        if sensors.__len__() == 0:
            _LOGGER.debug(
                "No sensors were found in device data for category '%s'",
                endpoint_type,
            )
            return

        entity = {
            "name": device_data.get("Label") or device_data.get("Name"),
            "sensors": sensors,
            "type": device_data.get("Type", ""),
            "model": f"{endpoint_type.value}",
            "coordinator_name": self._coordinator_name,
            "last_updated": proccess_time.isoformat(),
        }

        # Initialize or update device entry with sensors
        existing_device = devices.get(serial_no)
        existing_device = (
            self._create_synthetic_device_if_applicable(
                endpoint_type, serial_no, device_data
            )
            if not existing_device
            else existing_device
        )

        if not existing_device or endpoint_type._is_device:
            existing_entities = existing_device["entities"] if existing_device else {}
            existing_entities[endpoint_type.value] = entity
            devices[serial_no] = {
                "name": device_data.get("Label") or device_data.get("Name"),
                "serial_no": serial_no,
                "model": f"{endpoint_type.value}",
                "entities": existing_entities,
            }
        else:
            existing_device["entities"][endpoint_type.value] = entity
            devices[serial_no] = existing_device

        _LOGGER.debug("Processed HouseCheck device for category %s", endpoint_type)

    def _create_synthetic_device_if_applicable(
        self,
        endpoint_type: DataEndpointType,
        serial_no: str,
        device_data: dict[Any, Any],
    ) -> dict[str, Any] | None:
        if endpoint_type.is_device:
            return None

        device: dict[str, Any] = {
            "name": device_data.get("Label") or device_data.get("Name"),
            "serial_no": serial_no,
            "entities": {},
        }
        type: str = device_data.get("Type", "")
        if type.upper() == "KEYPAD":
            device["model"] = "Keypad"
            return device
        elif type.upper() == "SMARTSIREN":
            device["model"] = "Siren"
            return device
        elif type.upper() == "CAMERAPIR":
            device["model"] = "Camera"
            return device
        elif (
            endpoint_type == DataEndpointType.HUMIDITY
            or endpoint_type == DataEndpointType.TEMPERATURE
            or endpoint_type == DataEndpointType.TEMPERATURE_LEGACY
        ):
            device["model"] = "Climate"
            return device
        else:
            return None

    async def process_event_logs(
        self,
        api_data: dict[DataEndpointType, APIResponse],
        devices: dict[str, Any],
    ) -> dict[str, Any]:
        """Update latest alarm and door event summaries from the Sector log."""
        response = api_data.get(DataEndpointType.LOGS)
        if response is None or not response.is_ok() or not response.is_json():
            return {}
        if not isinstance(response.response_data, dict):
            return {}
        records = response.response_data.get("Records", [])
        if not isinstance(records, list):
            return {}

        # Exact labels are used because the API exposes LockName, not a lock ID.
        # Ambiguous labels must not be assigned to any device.
        serials_by_name: dict[str, list[str]] = {}
        for serial, device in devices.items():
            entity = device.get("entities", {}).get(DataEndpointType.LOCK_STATUS.value)
            name = entity.get("name") if entity else None
            if isinstance(name, str) and name:
                serials_by_name.setdefault(name, []).append(serial)

        parsed_records: list[tuple[datetime, dict[str, Any]]] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            timestamp = self._parse_event_time(record.get("Time"))
            if timestamp is not None:
                parsed_records.append((timestamp, record))
        parsed_records.sort(key=lambda item: item[0])

        grouped_events: dict[str, dict[str, list[dict[str, Any]]]] = {}
        panel_entity = devices.get(self._panel_id, {}).get("entities", {}).get(
            DataEndpointType.PANEL_STATUS.value
        )
        for event_time, record in parsed_records:
            event_type = record.get("EventType")
            if not isinstance(event_type, str):
                continue
            event_type = event_type.lower()
            time_value = event_time.isoformat()
            user_value = record.get("User")
            user = (
                user_value
                if isinstance(user_value, str) and user_value.strip()
                else None
            )
            channel_value = record.get("Channel")
            channel = (
                channel_value
                if isinstance(channel_value, str) and channel_value.strip()
                else None
            )

            if event_type == "disarmed" and panel_entity is not None:
                old_time = self._parse_event_time(panel_entity.get("changed_by_time"))
                if old_time is None or event_time > old_time:
                    panel_entity.update(
                        changed_by=user,
                        changed_by_channel=channel,
                        changed_by_time=time_value,
                    )
                continue

            if event_type not in ("lock", "unlock"):
                continue
            lock_name = record.get("LockName")
            if not isinstance(lock_name, str) or not lock_name:
                continue
            matching_serials = serials_by_name.get(lock_name, [])
            if len(matching_serials) != 1:
                continue
            serial = matching_serials[0]
            lock_entity = devices[serial]["entities"][
                DataEndpointType.LOCK_STATUS.value
            ]
            prefix = "last_locked" if event_type == "lock" else "last_unlocked"
            old_time = self._parse_event_time(lock_entity.get(f"{prefix}_time"))
            if old_time is None or event_time > old_time:
                lock_entity.update(
                    {
                        f"{prefix}_by": user,
                        f"{prefix}_channel": channel,
                        f"{prefix}_time": time_value,
                    }
                )

            grouped_events.setdefault(serial, {}).setdefault(event_type, []).append(
                {
                    "time": time_value,
                    "formatted_event": f"{event_type.capitalize()} event",
                }
            )
        return grouped_events

    @staticmethod
    def _parse_event_time(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt_util.UTC)
        return parsed.astimezone(dt_util.UTC)
