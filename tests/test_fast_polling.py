import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sector import (
    _async_register_fast_polling_service,
    async_unload_entry,
)
from custom_components.sector.const import (
    CONF_DURATION,
    CONF_PANEL_ID,
    DATA_FAST_POLLING_COORDINATORS,
    DOMAIN,
    FAST_POLLING_DEFAULT_DURATION,
    FAST_POLLING_INTERVAL,
    SERVICE_ENABLE_FAST_POLLING,
)
from custom_components.sector.coordinator import (
    DeviceRegistry,
    SectorDeviceDataUpdateCoordinator,
)


class _Timer:
    def __init__(self, delay, callback) -> None:
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


def _patch_timer(monkeypatch):
    timers = []

    def schedule(_hass, delay, callback):
        timer = _Timer(delay, callback)
        timers.append(timer)
        return timer.cancel

    monkeypatch.setattr("custom_components.sector.coordinator.async_call_later", schedule)
    return timers


def _entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fixture Sector panel",
        data={CONF_PANEL_ID: "FIXTURE_PANEL"},
    )
    entry.add_to_hass(hass)
    return entry


def _coordinator(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    name: str = "SectorDoorLockDeviceDataUpdateCoordinator",
    interval: timedelta = timedelta(seconds=60),
) -> SectorDeviceDataUpdateCoordinator:
    parent = Mock()
    parent.async_add_listener = Mock(return_value=lambda: None)
    coordinator = SectorDeviceDataUpdateCoordinator(
        hass,
        entry,
        Mock(),
        parent,
        DeviceRegistry(),
        name,
        update_interval=interval,
    )
    coordinator._async_update_data = AsyncMock(
        return_value={"device_registry": DeviceRegistry(), "logs": {}}
    )
    return coordinator


async def test_lock_coordinator_starts_with_sixty_second_interval(
    hass: HomeAssistant,
) -> None:
    coordinator = _coordinator(hass, _entry(hass))

    assert coordinator.update_interval == timedelta(seconds=60)


async def test_service_activates_only_registered_lock_coordinators(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    first_entry = _entry(hass)
    second_entry = _entry(hass)
    first_lock = _coordinator(hass, first_entry)
    second_lock = _coordinator(hass, second_entry)
    other_coordinator = _coordinator(
        hass,
        _entry(hass),
        "SectorSmartPlugDeviceDataUpdateCoordinator",
        timedelta(minutes=15),
    )
    _async_register_fast_polling_service(hass, first_entry, first_lock)
    _async_register_fast_polling_service(hass, second_entry, second_lock)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_ENABLE_FAST_POLLING,
        {CONF_DURATION: 45},
        blocking=True,
    )

    assert first_lock.update_interval == FAST_POLLING_INTERVAL
    assert second_lock.update_interval == FAST_POLLING_INTERVAL
    assert other_coordinator.update_interval == timedelta(minutes=15)
    assert [timer.delay for timer in timers] == [45, 45]


async def test_service_uses_default_duration(hass: HomeAssistant, monkeypatch) -> None:
    timers = _patch_timer(monkeypatch)
    entry = _entry(hass)
    coordinator = _coordinator(hass, entry)
    _async_register_fast_polling_service(hass, entry, coordinator)

    await hass.services.async_call(
        DOMAIN, SERVICE_ENABLE_FAST_POLLING, {}, blocking=True
    )

    assert timers[0].delay == FAST_POLLING_DEFAULT_DURATION
    assert coordinator.update_interval == FAST_POLLING_INTERVAL


async def test_fast_polling_expiry_restores_normal_interval(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    coordinator = _coordinator(hass, _entry(hass))
    coordinator.async_refresh = AsyncMock()

    await coordinator.async_enable_fast_polling(20)
    await timers[0].callback(datetime.now())

    assert coordinator.update_interval == timedelta(seconds=60)
    assert coordinator._fast_polling_active is False
    coordinator.async_refresh.assert_awaited_once()


async def test_interval_changes_reschedule_using_the_new_interval(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    coordinator = _coordinator(hass, _entry(hass))
    coordinator.async_add_listener(lambda: None)
    scheduled_delays = []
    original_call_at = hass.loop.call_at

    def record_call_at(when, callback, *args, context=None):
        scheduled_delays.append(when - hass.loop.time())
        return original_call_at(when, callback, *args, context=context)

    monkeypatch.setattr(hass.loop, "call_at", record_call_at)

    await coordinator.async_enable_fast_polling(20)
    assert 2 <= scheduled_delays[-1] <= 3.5

    await timers[0].callback(datetime.now())

    assert 59 <= scheduled_delays[-1] <= 60.5


async def test_repeated_service_extends_one_timer_without_extra_refresh(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    entry = _entry(hass)
    coordinator = _coordinator(hass, entry)
    coordinator.async_refresh = AsyncMock()
    _async_register_fast_polling_service(hass, entry, coordinator)

    await hass.services.async_call(
        DOMAIN, SERVICE_ENABLE_FAST_POLLING, {CONF_DURATION: 20}, blocking=True
    )
    first_timer = timers[0]
    await hass.services.async_call(
        DOMAIN, SERVICE_ENABLE_FAST_POLLING, {CONF_DURATION: 70}, blocking=True
    )

    assert first_timer.cancelled
    assert [timer.delay for timer in timers if not timer.cancelled] == [70]
    coordinator.async_refresh.assert_awaited_once()


async def test_new_service_call_during_update_does_not_overlap_or_queue_refreshes(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    entry = _entry(hass)
    coordinator = _coordinator(hass, entry)
    update_started = asyncio.Event()
    release_update = asyncio.Event()
    active_updates = 0
    maximum_active_updates = 0

    async def update_data():
        nonlocal active_updates, maximum_active_updates
        active_updates += 1
        maximum_active_updates = max(maximum_active_updates, active_updates)
        update_started.set()
        await release_update.wait()
        active_updates -= 1
        return {"device_registry": DeviceRegistry(), "logs": {}}

    coordinator._async_update_data = update_data
    _async_register_fast_polling_service(hass, entry, coordinator)
    first_call = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            SERVICE_ENABLE_FAST_POLLING,
            {CONF_DURATION: 30},
            blocking=True,
        )
    )
    await update_started.wait()

    await hass.services.async_call(
        DOMAIN,
        SERVICE_ENABLE_FAST_POLLING,
        {CONF_DURATION: 90},
        blocking=True,
    )
    assert len(timers) == 2
    assert active_updates == 1

    release_update.set()
    await first_call

    assert maximum_active_updates == 1
    assert coordinator.update_interval == FAST_POLLING_INTERVAL


async def test_failed_api_refresh_does_not_disable_fast_polling(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    coordinator = _coordinator(hass, _entry(hass))
    coordinator._async_update_data = AsyncMock(side_effect=UpdateFailed("fixture"))

    await coordinator.async_enable_fast_polling(30)

    assert coordinator._fast_polling_active is True
    assert coordinator.update_interval == FAST_POLLING_INTERVAL
    assert len(timers) == 1


async def test_config_entry_unload_cancels_timer_and_removes_service(
    hass: HomeAssistant, monkeypatch
) -> None:
    timers = _patch_timer(monkeypatch)
    entry = _entry(hass)
    coordinator = _coordinator(hass, entry)
    _async_register_fast_polling_service(hass, entry, coordinator)
    await coordinator.async_enable_fast_polling(60)
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    assert await async_unload_entry(hass, entry)

    assert timers[0].cancelled
    assert coordinator.update_interval == timedelta(seconds=60)
    assert not hass.services.has_service(DOMAIN, SERVICE_ENABLE_FAST_POLLING)


async def test_service_stays_registered_until_last_config_entry_unloads(
    hass: HomeAssistant, monkeypatch
) -> None:
    _patch_timer(monkeypatch)
    first_entry = _entry(hass)
    second_entry = _entry(hass)
    first_lock = _coordinator(hass, first_entry)
    second_lock = _coordinator(hass, second_entry)
    _async_register_fast_polling_service(hass, first_entry, first_lock)
    _async_register_fast_polling_service(hass, second_entry, second_lock)
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    assert await async_unload_entry(hass, first_entry)
    assert hass.services.has_service(DOMAIN, SERVICE_ENABLE_FAST_POLLING)

    assert await async_unload_entry(hass, second_entry)
    assert not hass.services.has_service(DOMAIN, SERVICE_ENABLE_FAST_POLLING)
