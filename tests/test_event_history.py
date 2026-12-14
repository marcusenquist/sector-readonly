from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sector.client import APIResponse, SectorAlarmAPI
from custom_components.sector.coordinator import (
    DeviceRegistry,
    SectorDeviceDataUpdateCoordinator,
    _DeviceProcessor,
)
from custom_components.sector.endpoints import DataEndpointType
from custom_components.sector.event import (
    SectorAlarmEvent,
    async_setup_entry as async_setup_event_entry,
)
from custom_components.sector.sensor import async_setup_entry
from custom_components.sector.const import RUNTIME_DATA


def _devices(*locks: tuple[str, str]) -> dict:
    devices = {
        "PANEL": {
            "serial_no": "PANEL",
            "name": "Panel",
            "model": "Panel",
            "entities": {
                DataEndpointType.PANEL_STATUS.value: {
                    "name": "Panel",
                    "sensors": {"alarm_status": 1},
                    "model": DataEndpointType.PANEL_STATUS.value,
                    "coordinator_name": "panel-coordinator",
                }
            },
        }
    }
    for serial, name in locks:
        devices[serial] = {
            "serial_no": serial,
            "name": name,
            "model": "Smart Lock",
            "entities": {
                DataEndpointType.LOCK_STATUS.value: {
                    "name": name,
                    "sensors": {"lock_status": "locked"},
                    "model": DataEndpointType.LOCK_STATUS.value,
                    "coordinator_name": "lock-coordinator",
                }
            },
        }
    return devices


def _api_data(*records: dict) -> dict:
    return {
        DataEndpointType.LOGS: APIResponse(
            200, {"Records": list(records)}, True
        )
    }


@pytest.mark.parametrize("event_order", ["oldest_first", "newest_first"])
async def test_latest_disarmed_and_lock_events_are_selected_by_time(
    hass: HomeAssistant, event_order: str
) -> None:
    devices = _devices(("LOCK_A", "Front door"), ("LOCK_B", "Garage"))
    processor = _DeviceProcessor(hass, "PANEL", "lock-coordinator")
    records = [
        {
            "EventType": "lock",
            "LockName": "Front door",
            "Time": "2026-01-02T10:00:00Z",
            "User": "Fixture User A",
            "Channel": "App",
        },
        {
            "EventType": "disarmed",
            "Time": "2026-01-04T10:00:00Z",
            "User": "Fixture Alarm User",
            "Channel": "Web",
        },
        {
            "EventType": "unlock",
            "LockName": "Garage",
            "Time": "2026-01-03T10:00:00Z",
            "User": "Fixture User B",
            "Channel": "Keypad",
        },
        {
            "EventType": "lock",
            "LockName": "Front door",
            "Time": "2026-01-01T10:00:00Z",
            "User": "Fixture Older User",
            "Channel": "App",
        },
        {
            "EventType": "unlock",
            "LockName": "Front door",
            "Time": "2026-01-03T11:00:00Z",
            "User": "Fixture User C",
            "Channel": "App",
        },
    ]
    if event_order == "newest_first":
        records.reverse()

    grouped = await processor.process_event_logs(_api_data(*records), devices)

    panel = devices["PANEL"]["entities"][DataEndpointType.PANEL_STATUS.value]
    front = devices["LOCK_A"]["entities"][DataEndpointType.LOCK_STATUS.value]
    garage = devices["LOCK_B"]["entities"][DataEndpointType.LOCK_STATUS.value]
    assert (
        panel["changed_by"],
        panel["changed_by_channel"],
        panel["changed_by_time"],
    ) == ("Fixture Alarm User", "Web", "2026-01-04T10:00:00+00:00")
    assert (front["last_locked_by"], front["last_locked_time"]) == (
        "Fixture User A", "2026-01-02T10:00:00+00:00"
    )
    assert (front["last_unlocked_by"], front["last_unlocked_channel"]) == (
        "Fixture User C", "App"
    )
    assert garage["last_unlocked_by"] == "Fixture User B"
    assert set(grouped) == {"LOCK_A", "LOCK_B"}


async def test_newer_disarmed_without_user_or_channel_clears_old_details(
    hass: HomeAssistant,
) -> None:
    devices = _devices(("LOCK_A", "Front door"))
    processor = _DeviceProcessor(hass, "PANEL", "lock-coordinator")
    panel = devices["PANEL"]["entities"][DataEndpointType.PANEL_STATUS.value]
    panel.update(
        changed_by="Previous Fixture User",
        changed_by_channel="App",
        changed_by_time="2026-01-01T00:00:00Z",
    )

    await processor.process_event_logs(
        _api_data(
            {"EventType": "disarmed", "Time": "2026-01-02T00:00:00Z"},
            {"EventType": "disarmed", "Time": "invalid", "User": "Ignored"},
        ),
        devices,
    )

    assert panel["changed_by"] is None
    assert panel["changed_by_channel"] is None
    assert panel["changed_by_time"] == "2026-01-02T00:00:00+00:00"


async def test_lock_events_require_unique_name_and_valid_time(hass: HomeAssistant) -> None:
    devices = _devices(("LOCK_A", "Front door"), ("LOCK_B", "Front door"), ("LOCK_C", "Garage"))
    processor = _DeviceProcessor(hass, "PANEL", "lock-coordinator")
    await processor.process_event_logs(
        _api_data(
            {
                "EventType": "lock",
                "LockName": "Front door",
                "Time": "2026-01-01T00:00:00Z",
                "User": "Wrong",
            },
            {"EventType": "unlock", "LockName": "Unknown", "Time": "2026-01-01T00:00:00Z"},
            {"EventType": "lock", "Time": "2026-01-02T00:00:00Z"},
            {"EventType": "unlock", "LockName": "Garage", "Time": "invalid"},
            {"EventType": "lock", "LockName": "Garage", "User": "Missing time"},
            {"EventType": "unlock", "LockName": "Garage", "Time": "2026-01-03T00:00:00Z"},
        ),
        devices,
    )
    assert "last_locked_time" not in devices["LOCK_A"]["entities"]["Smart Lock"]
    assert "last_locked_time" not in devices["LOCK_B"]["entities"]["Smart Lock"]
    garage = devices["LOCK_C"]["entities"]["Smart Lock"]
    assert garage["last_unlocked_by"] is None
    assert garage["last_unlocked_channel"] is None
    assert garage["last_unlocked_time"] == "2026-01-03T00:00:00+00:00"


async def test_no_new_relevant_events_preserves_summaries(hass: HomeAssistant) -> None:
    devices = _devices(("LOCK_A", "Front door"))
    processor = _DeviceProcessor(hass, "PANEL", "lock-coordinator")
    panel = devices["PANEL"]["entities"][DataEndpointType.PANEL_STATUS.value]
    lock = devices["LOCK_A"]["entities"][DataEndpointType.LOCK_STATUS.value]
    panel.update(changed_by="Known", changed_by_time="2026-01-01T00:00:00Z")
    lock.update(last_locked_by="Known", last_locked_time="2026-01-01T00:00:00Z")

    await processor.process_event_logs(
        _api_data(
            {"EventType": "armed", "Time": "2026-01-02T00:00:00Z"},
            {
                "EventType": "lock",
                "LockName": "Front door",
                "Time": "2025-12-31T00:00:00Z",
                "User": "Older",
            },
        ),
        devices,
    )
    assert panel["changed_by"] == "Known"
    assert lock["last_locked_by"] == "Known"


async def test_event_attributes_are_exposed_on_existing_sensor_ids(
    hass: HomeAssistant,
) -> None:
    registry = DeviceRegistry()
    for serial, name, model, key, value, metadata in (
        (
            "PANEL",
            "Panel",
            "Alarm panel",
            "alarm_status",
            1,
            {
                "changed_by": "Fixture User A",
                "changed_by_channel": "App",
                "changed_by_time": "2026-01-01T00:00:00+00:00",
            },
        ),
        (
            "LOCK",
            "Front door",
            "Smart Lock",
            "lock_status",
            "locked",
            {
                "last_locked_by": "Fixture User B",
                "last_locked_channel": "Keypad",
                "last_locked_time": "2026-01-02T00:00:00+00:00",
                "last_unlocked_by": None,
                "last_unlocked_channel": None,
                "last_unlocked_time": None,
            },
        ),
    ):
        registry.register_device({
            "serial_no": serial,
            "name": name,
            "model": model,
            "entities": {model: {
                "name": name,
                "model": model,
                "coordinator_name": "metadata-coordinator",
                "sensors": {key: value},
                **metadata,
            }},
        })
    coordinator = Mock(spec=DataUpdateCoordinator)
    coordinator.data = {"device_registry": registry}
    coordinator.name = "metadata-coordinator"
    entry = Mock()
    entry.runtime_data = {RUNTIME_DATA.DEVICE_COORDINATORS: [coordinator]}
    entities = []

    await async_setup_entry(hass, entry, entities.extend)

    by_id = {entity.unique_id: entity for entity in entities}
    assert set(by_id) == {"PANEL_alarm_status", "LOCK_lock_status"}
    assert (
        by_id["PANEL_alarm_status"].extra_state_attributes["changed_by"]
        == "Fixture User A"
    )
    lock_attrs = by_id["LOCK_lock_status"].extra_state_attributes
    assert lock_attrs["last_locked_channel"] == "Keypad"
    assert lock_attrs["last_unlocked_by"] is None


async def test_event_entities_are_created_at_startup_from_device_registry(
    hass: HomeAssistant,
) -> None:
    registry = DeviceRegistry()
    registry.register_device(
        {
            "serial_no": "LOCK_A",
            "name": "Front door",
            "model": "Smart Lock",
            "entities": {},
        }
    )
    registry.register_device(
        {
            "serial_no": "LOCK_B",
            "name": "Front door",
            "model": "Smart Lock",
            "entities": {},
        }
    )
    coordinator = Mock(spec=SectorDeviceDataUpdateCoordinator)
    coordinator.data = {"device_registry": registry, "logs": {}}
    coordinator.get_processed_events.return_value = {
        "LOCK_A": {"unlock": [{"time": "2026-01-01T10:00:00+00:00"}]},
        "LOCK_B": {"lock": [{"time": "2026-01-01T10:01:00+00:00"}]},
    }
    coordinator.get_device_info.side_effect = lambda serial: (
        SectorDeviceDataUpdateCoordinator.get_device_info(coordinator, serial)
    )
    entry = Mock()
    entry.runtime_data = {RUNTIME_DATA.DEVICE_COORDINATORS: [coordinator]}
    entities = []

    await async_setup_event_entry(hass, entry, entities.extend)

    assert len(entities) == 2
    assert {entity.name for entity in entities} == {"Front door Event Log"}
    assert {entity.unique_id for entity in entities} == {
        "LOCK_A_event",
        "LOCK_B_event",
    }


async def test_event_setup_skips_missing_device_information(hass: HomeAssistant) -> None:
    coordinator = Mock(spec=SectorDeviceDataUpdateCoordinator)
    coordinator.data = {"device_registry": DeviceRegistry(), "logs": {}}
    coordinator.get_processed_events.return_value = {
        "MISSING_LOCK": {"lock": [{"time": "2026-01-01T10:00:00+00:00"}]}
    }
    coordinator.get_device_info.side_effect = lambda serial: (
        SectorDeviceDataUpdateCoordinator.get_device_info(coordinator, serial)
    )
    entry = Mock()
    entry.runtime_data = {RUNTIME_DATA.DEVICE_COORDINATORS: [coordinator]}
    entities = []

    await async_setup_event_entry(hass, entry, entities.extend)

    assert entities == []


def test_event_platform_reads_normalized_processor_keys() -> None:
    coordinator = Mock(spec=DataUpdateCoordinator)
    event = SectorAlarmEvent(
        coordinator,
        "LOCK",
        {"name": "Front door", "model": "Smart Lock"},
    )
    event._events = [
        {
            "time": "2026-01-01T00:00:00+00:00",
            "formatted_event": "Unlock event",
        }
    ]

    assert event.unique_id == "LOCK_event"
    assert event.event_types == ["lock", "unlock"]
    assert event.extra_state_attributes == {
        "time": "2026-01-01T00:00:00+00:00",
        "formatted_event": "Unlock event",
    }


async def test_logs_pagination_uses_configured_parameters_and_fetches_history() -> None:
    api = SectorAlarmAPI(Mock(), "PANEL", Mock())
    api._get_with_retry = AsyncMock(
        side_effect=[
            APIResponse(
                200,
                {
                    "Records": [
                        {"Time": f"2026-01-0{i}T00:00:00Z"}
                        for i in range(1, 6)
                    ]
                },
                True,
            ),
            APIResponse(200, {"Records": [{"Time": "2025-12-31T00:00:00Z"}]}, True),
        ]
    )
    url = (
        "https://mypagesapi.sectoralarm.net/api/v2/panel/logs?"
        "panelid=PANEL&pageNumber=1&pageSize=5"
    )

    response = await api._retrieve_log_history(url)

    assert response.is_ok()
    assert len(response.response_data["Records"]) == 6
    requested_urls = [call.args[0] for call in api._get_with_retry.await_args_list]
    assert "pageNumber=1" in requested_urls[0]
    assert "pageNumber=2" in requested_urls[1]
    assert all("pageSize=5" in requested_url for requested_url in requested_urls)
    assert api._latest_log_time.isoformat() == "2026-01-05T00:00:00+00:00"


async def test_logs_refresh_stops_at_previous_time_cursor() -> None:
    api = SectorAlarmAPI(Mock(), "PANEL", Mock())
    api._latest_log_time = api._parse_log_time("2026-01-05T00:00:00Z")
    api._get_with_retry = AsyncMock(
        return_value=APIResponse(
            200,
            {
                "Records": [
                    {"Time": "2026-01-06T00:00:00Z"},
                    {"Time": "2026-01-05T00:00:00Z"},
                    {"Time": "2026-01-04T00:00:00Z"},
                ]
            },
            True,
        )
    )

    response = await api._retrieve_log_history(
        "https://mypagesapi.sectoralarm.net/api/v2/panel/logs?panelid=PANEL&pageNumber=1&pageSize=5"
    )

    assert len(response.response_data["Records"]) == 3
    api._get_with_retry.assert_awaited_once()


async def test_coordinator_processes_logs_during_initial_setup(
    hass: HomeAssistant,
) -> None:
    panel_info = {
        "Capabilities": [],
        "Locks": [{"Label": "Front door", "SerialNo": "LOCK", "Status": "lock"}],
        "Smartplugs": [],
        "Temperatures": [],
    }
    panel_coordinator = Mock()
    panel_coordinator.data = {"panel_info": panel_info}
    panel_coordinator.async_add_listener = Mock()
    api = AsyncMock()
    api.retrieve_all_data.return_value = {
        DataEndpointType.LOCK_STATUS: APIResponse(
            200,
            [{"Label": "Front door", "SerialNo": "LOCK", "Status": "lock"}],
            True,
        ),
        DataEndpointType.LOGS: APIResponse(
            200,
            {
                "Records": [
                    {
                        "EventType": "unlock",
                        "LockName": "Front door",
                        "Time": "2026-01-01T10:00:00Z",
                        "User": "Fixture User",
                    }
                ]
            },
            True,
        ),
    }
    entry = MockConfigEntry(
        domain="sector",
        title="Test Panel",
        data={"panel_id": "PANEL"},
    )
    entry.add_to_hass(hass)
    registry = DeviceRegistry()
    coordinator = SectorDeviceDataUpdateCoordinator(
        hass,
        entry,
        api,
        panel_coordinator,
        registry,
        "lock-coordinator",
        optional_endpoints={DataEndpointType.LOCK_STATUS, DataEndpointType.LOGS},
    )

    await coordinator._async_setup()

    assert DataEndpointType.LOGS in coordinator._data_endpoints
    lock = registry.fetch_device("LOCK")["entities"]["Smart Lock"]
    assert lock["last_unlocked_by"] == "Fixture User"
    assert lock["last_unlocked_time"] == "2026-01-01T10:00:00+00:00"
