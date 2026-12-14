"""Sector Alarm API endpoints."""

from enum import Enum
from urllib.parse import unquote, urlsplit

API_URL = "https://mypagesapi.sectoralarm.net"


class DataEndpointType(Enum):
    LOGS = "Logs", True, False
    PANEL_STATUS = "Alarm panel", True, False
    SMART_PLUG_STATUS = "Smart Plug", True, False
    LOCK_STATUS = "Smart Lock", True, False
    DOOR_AND_WINDOW = "Door/Window Sensor", True, True
    LEAKAGE_DETECTOR = "Leakage Detector", True, True
    SMOKE_DETECTOR = "Smoke Detector", True, True
    CAMERAS = "Camera", True, True
    HUMIDITY = "Humidity Sensor", False, True
    TEMPERATURE = "Temperature Sensor V2", False, True
    TEMPERATURE_LEGACY = "Temperature Sensor", False, False

    def __new__(cls, *args, **kwds):
        obj = object.__new__(cls)
        obj._value_ = args[0]
        return obj

    def __init__(self, _: str, is_device: bool, is_house_check_endpoint: bool):
        self._is_device = is_device
        self._is_house_check_endpoint = is_house_check_endpoint

    def __str__(self):
        return self.value

    @property
    def is_device(self):
        return self._is_device

    @property
    def is_house_check_endpoint(self):
        return self._is_house_check_endpoint


class AuthEndpointType(Enum):
    LOGIN = "Login"


class DataEndpoint:
    def __init__(self, type: DataEndpointType, method: str, uri: str) -> None:
        self._endpoint_type = type
        self._method = method
        self._uri = uri

    def __str__(self) -> str:
        return f"DataEndpoint(type={self._endpoint_type}, method={self._method}, uri={self._uri})"

    def __repr__(self) -> str:
        return (
            f"DataEndpoint(type={self._endpoint_type!r}, "
            f"method={self._method!r}, uri={self._uri!r})"
        )

    def uri(self, panel_id: str) -> str:
        return self._uri.format(panelId=panel_id)

    def method(self) -> str:
        return self._method

    def type(self) -> DataEndpointType:
        return self._endpoint_type


class AuthEndpoint:
    def __init__(self, type: AuthEndpointType, method: str, uri: str) -> None:
        self._endpoint_type = type
        self._method = method
        self._uri = uri

    def __str__(self) -> str:
        return f"AuthEndpoint(type={self._endpoint_type}, method={self._method}, uri={self._uri})"

    def __repr__(self) -> str:
        return (
            f"AuthEndpoint(type={self._endpoint_type!r}, "
            f"method={self._method!r}, uri={self._uri!r})"
        )

    def uri(self) -> str:
        return self._uri

    def method(self) -> str:
        return self._method

    def type(self) -> AuthEndpointType:
        return self._endpoint_type


DATA_ENDPOINTS: set[DataEndpoint] = {
    DataEndpoint(
        type=DataEndpointType.LOGS,
        method="GET",
        uri=f"{API_URL}/api/v2/panel/logs?panelid={{panelId}}&pageNumber=1&pageSize=5",
    ),
    DataEndpoint(
        type=DataEndpointType.PANEL_STATUS,
        method="GET",
        uri=f"{API_URL}/api/panel/GetPanelStatus?panelId={{panelId}}",
    ),
    DataEndpoint(
        type=DataEndpointType.SMART_PLUG_STATUS,
        method="GET",
        uri=f"{API_URL}/api/panel/GetSmartplugStatus?panelId={{panelId}}",
    ),
    DataEndpoint(
        type=DataEndpointType.LOCK_STATUS,
        method="GET",
        uri=f"{API_URL}/api/panel/GetLockStatus?panelId={{panelId}}",
    ),
    DataEndpoint(
        type=DataEndpointType.TEMPERATURE_LEGACY,
        method="GET",
        uri=f"{API_URL}/api/Panel/GetTemperatures?panelId={{panelId}}",
    ),
    DataEndpoint(
        type=DataEndpointType.DOOR_AND_WINDOW,
        method="POST",
        uri=f"{API_URL}/api/housecheck/doorsandwindows",
    ),
    DataEndpoint(
        type=DataEndpointType.HUMIDITY,
        method="GET",
        uri=f"{API_URL}/api/housecheck/panels/{{panelId}}/humidity",
    ),
    DataEndpoint(
        type=DataEndpointType.TEMPERATURE,  # Seems not be used by Sector App
        method="POST",
        uri=f"{API_URL}/api/v2/housecheck/temperatures",
    ),
    DataEndpoint(
        type=DataEndpointType.LEAKAGE_DETECTOR,  # Seems not be used by Sector App
        method="POST",
        uri=f"{API_URL}/api/v2/housecheck/leakagedetectors",
    ),
    DataEndpoint(
        type=DataEndpointType.SMOKE_DETECTOR,  # Seems not be used by Sector App
        method="POST",
        uri=f"{API_URL}/api/v2/housecheck/smokedetectors",
    ),
    DataEndpoint(
        type=DataEndpointType.CAMERAS,  # Not yet supported
        method="GET",
        uri=f"{API_URL}/api/v2/housecheck/cameras/{{panelId}}",
    ),
}

AUTH_ENDPOINTS: set[AuthEndpoint] = {
    AuthEndpoint(
        type=AuthEndpointType.LOGIN,
        method="POST",
        uri=f"{API_URL}/api/Login/Login",
    ),
}


def fetch_data_endpoints(types: set[DataEndpointType]) -> set[DataEndpoint]:
    result: set[DataEndpoint] = {e for e in DATA_ENDPOINTS if e.type() in types}
    return result


def fetch_auth_endpoint(type: AuthEndpointType) -> AuthEndpoint:
    for endpoint in AUTH_ENDPOINTS:
        if endpoint.type() == type:
            return endpoint
    raise NotImplementedError(f"Unsupported endpoint type {type}")


# This is a security allowlist, independent of DATA_ENDPOINTS. Adding a data
# endpoint must never implicitly make it callable by the API client.
READ_ONLY_POST_PATHS = frozenset(
    {
        "/api/housecheck/doorsandwindows",
        "/api/v2/housecheck/temperatures",
        "/api/v2/housecheck/leakagedetectors",
        "/api/v2/housecheck/smokedetectors",
        "/api/camera/GetCameraImage",
    }
)
READ_ONLY_GET_PATHS = frozenset(
    {
        "/api/v2/panel/logs",
        "/api/panel/GetPanelStatus",
        "/api/panel/GetSmartplugStatus",
        "/api/panel/GetLockStatus",
        "/api/Panel/GetTemperatures",
        "/api/account/GetPanelList",
        "/api/Panel/GetPanel",
    }
)
READ_ONLY_GET_PATH_TEMPLATES = frozenset(
    {
        "/api/v2/housecheck/cameras/{panelId}",
        "/api/housecheck/panels/{panelId}/humidity",
    }
)


def is_read_only_post_url(url: str) -> bool:
    """Return whether a URL is an explicitly permitted data-reading POST."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == urlsplit(API_URL).netloc
        and parsed.path in READ_ONLY_POST_PATHS
    )


def is_read_only_get_url(url: str) -> bool:
    """Return whether a URL is an explicitly permitted data-reading GET."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != urlsplit(API_URL).netloc:
        return False
    if parsed.path in READ_ONLY_GET_PATHS:
        return True
    actual_segments = parsed.path.split("/")
    for template in READ_ONLY_GET_PATH_TEMPLATES:
        template_segments = template.split("/")
        if len(actual_segments) != len(template_segments):
            continue
        for actual, expected in zip(actual_segments, template_segments, strict=True):
            if expected == "{panelId}":
                decoded_segment = unquote(actual)
                if not decoded_segment or "/" in decoded_segment:
                    break
            elif actual != expected:
                break
        else:
            return True
    return False
