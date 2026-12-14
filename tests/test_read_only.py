from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from custom_components.sector import endpoints as sector_endpoints
from custom_components.sector.client import ApiError, SectorAlarmAPI
from custom_components.sector.const import PLATFORMS, RUNTIME_DATA
from custom_components.sector.coordinator import DeviceRegistry
from custom_components.sector.endpoints import (
    API_URL,
    AUTH_ENDPOINTS,
    DATA_ENDPOINTS as ENDPOINTS_DATA,
    DATA_ENDPOINTS,
    READ_ONLY_POST_PATHS,
    DataEndpoint,
    DataEndpointType,
    is_read_only_get_url,
    is_read_only_post_url,
)
from custom_components.sector.sensor import async_setup_entry


CONTROL_METHODS = {
    "arm_system",
    "disarm_system",
    "lock_door",
    "unlock_door",
    "turn_on_smartplug",
    "turn_off_smartplug",
}


def test_control_platforms_are_not_loaded() -> None:
    assert Platform.ALARM_CONTROL_PANEL not in PLATFORMS
    assert Platform.LOCK not in PLATFORMS
    assert Platform.SWITCH not in PLATFORMS
    assert set(PLATFORMS) == {
        Platform.BINARY_SENSOR,
        Platform.CAMERA,
        Platform.SENSOR,
        Platform.EVENT,
    }


def test_client_has_no_control_methods_or_control_endpoints() -> None:
    assert CONTROL_METHODS.isdisjoint(vars(SectorAlarmAPI))
    assert {endpoint.uri() for endpoint in AUTH_ENDPOINTS} == {
        f"{API_URL}/api/Login/Login"
    }
    assert not any(
        control_path in endpoint._uri.lower()
        for endpoint in DATA_ENDPOINTS
        for control_path in (
            "/api/panel/arm",
            "/api/panel/partialarm",
            "/api/panel/disarm",
            "/api/panel/lock",
            "/api/panel/unlock",
            "/api/panel/turnonsmartplug",
            "/api/panel/turnoffsmartplug",
        )
    )


def test_only_allowlisted_read_posts_are_permitted() -> None:
    post_data_endpoints = [
        endpoint for endpoint in DATA_ENDPOINTS if endpoint.method() == "POST"
    ]
    assert post_data_endpoints
    for endpoint in post_data_endpoints:
        assert is_read_only_post_url(endpoint._uri)
    assert "/api/camera/GetCameraImage" in READ_ONLY_POST_PATHS
    assert is_read_only_post_url(f"{API_URL}/api/camera/GetCameraImage")
    assert not is_read_only_post_url(f"{API_URL}/api/Panel/Arm")
    assert not is_read_only_post_url(
        "https://example.com/api/housecheck/doorsandwindows"
    )
    assert not is_read_only_post_url(
        "http://mypagesapi.sectoralarm.net/api/housecheck/doorsandwindows"
    )


def test_only_allowlisted_read_gets_are_permitted() -> None:
    assert is_read_only_get_url(f"{API_URL}/api/account/GetPanelList")
    assert is_read_only_get_url(f"{API_URL}/api/Panel/GetPanel?panelId=PANEL")
    for endpoint in DATA_ENDPOINTS:
        if endpoint.method() == "GET":
            assert is_read_only_get_url(endpoint._uri.replace("{panelId}", "PANEL"))
    assert not is_read_only_get_url(f"{API_URL}/api/Panel/Arm")
    assert not is_read_only_get_url(
        f"{API_URL}/api/panel/GetPanelStatus/arm"
    )
    assert not is_read_only_get_url(
        f"{API_URL}/api/v2/housecheck/cameras/PANEL/extra"
    )
    assert not is_read_only_get_url("https://example.com/api/account/GetPanelList")


def test_humidity_and_camera_get_paths_match_only_their_exact_templates() -> None:
    assert is_read_only_get_url(
        f"{API_URL}/api/housecheck/panels/PANEL_ID/humidity"
    )
    assert is_read_only_get_url(
        f"{API_URL}/api/v2/housecheck/cameras/PANEL_ID"
    )
    for path in (
        "/api/housecheck/panels/PANEL_ID/humidity/extra",
        "/api/housecheck/panels/PANEL_ID/other",
        "/api/housecheck/panels//humidity",
        "/api/housecheck/panels/PANEL_ID/humidity/PANEL_ID",
        "/api/v2/housecheck/cameras/PANEL_ID/extra",
        "/api/v2/housecheck/cameras/",
    ):
        assert not is_read_only_get_url(f"{API_URL}{path}")


async def test_unapproved_post_endpoint_is_not_implicitly_allowlisted(
    monkeypatch,
) -> None:
    new_endpoint = DataEndpoint(
        type=DataEndpointType.DOOR_AND_WINDOW,
        method="POST",
        uri=f"{API_URL}/api/v2/housecheck/newdata",
    )
    monkeypatch.setattr(
        "custom_components.sector.endpoints.DATA_ENDPOINTS",
        ENDPOINTS_DATA | {new_endpoint},
    )

    assert new_endpoint in sector_endpoints.DATA_ENDPOINTS
    assert not is_read_only_post_url(new_endpoint.uri("PANEL"))

    session = Mock()
    session.post = AsyncMock()
    api = SectorAlarmAPI(session, "PANEL", Mock())
    with pytest.raises(ApiError, match="not allowlisted"):
        await api._post(new_endpoint.uri("PANEL"), {"PanelId": "PANEL"})
    session.post.assert_not_called()


@pytest.mark.parametrize(
    "control_path",
    (
        "/api/Panel/Arm",
        "/api/Panel/PartialArm",
        "/api/Panel/Disarm",
        "/api/Panel/Lock",
        "/api/Panel/Unlock",
        "/api/Panel/TurnOnSmartplug",
        "/api/Panel/TurnOffSmartplug",
    ),
)
async def test_client_rejects_control_posts_without_network_call(
    control_path: str,
) -> None:
    session = Mock()
    session.post = AsyncMock()
    api = SectorAlarmAPI(session, "PANEL", Mock())

    with pytest.raises(ApiError, match="not allowlisted"):
        await api._post(f"{API_URL}{control_path}", {"PanelId": "PANEL"})

    session.post.assert_not_called()


async def test_client_rejects_non_allowlisted_get_without_network_call() -> None:
    session = Mock()
    session.get = AsyncMock()
    api = SectorAlarmAPI(session, "PANEL", Mock())

    with pytest.raises(ApiError, match="not allowlisted"):
        await api._get(f"{API_URL}/api/Panel/Arm")

    session.get.assert_not_called()


async def test_alarm_lock_and_plug_states_remain_readable(
    hass: HomeAssistant,
) -> None:
    registry = DeviceRegistry()
    for serial, model, key, value in (
        ("PANEL", "Alarm panel", "alarm_status", 3),
        ("LOCK", "Smart Lock", "lock_status", "unlock"),
        ("PLUG", "Smart Plug", "plug_status", "on"),
    ):
        registry.register_device(
            {
                "serial_no": serial,
                "name": model,
                "model": model,
                "entities": {
                    model: {
                        "name": model,
                        "model": model,
                        "coordinator_name": "read-only-coordinator",
                        "sensors": {key: value},
                    }
                },
            }
        )

    coordinator = Mock(spec=DataUpdateCoordinator)
    coordinator.data = {"device_registry": registry}
    coordinator.name = "read-only-coordinator"
    entry = Mock()
    entry.runtime_data = {RUNTIME_DATA.DEVICE_COORDINATORS: [coordinator]}
    entities = []

    await async_setup_entry(hass, entry, entities.extend)

    values = {
        entity.entity_description.key: entity.native_value for entity in entities
    }
    assert values == {
        "alarm_status": "armed_away",
        "lock_status": "unlock",
        "plug_status": "on",
    }
