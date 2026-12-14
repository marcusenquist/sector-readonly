"""Constants for the Sector Alarm integration."""

from datetime import timedelta
from enum import Enum

from homeassistant.const import Platform

DOMAIN = "sector"
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.SENSOR,
    Platform.EVENT,
]

CONF_PANEL_ID = "panel_id"
CONF_DURATION = "duration"
SERVICE_ENABLE_FAST_POLLING = "enable_fast_polling"
DATA_FAST_POLLING_COORDINATORS = "sector_fast_polling_coordinators"
FAST_POLLING_INTERVAL = timedelta(seconds=3)
FAST_POLLING_DEFAULT_DURATION = 90


class RUNTIME_DATA(Enum):
    DEVICE_COORDINATORS = ("Device coordinators list key",)
    SECTOR_ALARM_API = "Sector Alarm API object key"
