"""Constants for the Sector Alarm integration."""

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
class RUNTIME_DATA(Enum):
    DEVICE_COORDINATORS = ("Device coordinators list key",)
    SECTOR_ALARM_API = "Sector Alarm API object key"
