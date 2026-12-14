from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sector import async_migrate_entry
from custom_components.sector.const import DOMAIN


def _config_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fixture Sector panel",
        version=1,
        data={"email": "fixture@example.test", "password": "fake-test-password"},
    )
    entry.add_to_hass(hass)
    return entry


def _device(hass: HomeAssistant, entry: MockConfigEntry, *serials: str) -> str:
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, serial) for serial in serials},
        name="Fixture lock",
    )
    return device.id


def _entity(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    unique_id: str,
    *,
    domain: str = "event",
    device_id: str | None = None,
) -> er.RegistryEntry:
    return er.async_get(hass).async_get_or_create(
        domain,
        DOMAIN,
        unique_id,
        config_entry=entry,
        device_id=device_id,
    )


async def test_migrates_legacy_event_unique_id(hass: HomeAssistant) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )

    assert await async_migrate_entry(hass, entry)

    migrated = er.async_get(hass).async_get(old_entity.entity_id)
    assert migrated is not None
    assert migrated.unique_id == "LOCK_SERIAL_event"
    assert migrated.previous_unique_id == "Front door_event"
    assert entry.version == 2


async def test_migration_preserves_entity_id(hass: HomeAssistant) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )

    await async_migrate_entry(hass, entry)

    migrated = er.async_get(hass).async_get("event.front_door_event")
    assert migrated is not None
    assert migrated.entity_id == old_entity.entity_id
    assert migrated.unique_id == "LOCK_SERIAL_event"


async def test_migration_preserves_user_registry_settings(hass: HomeAssistant) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    registry = er.async_get(hass)
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )
    area = ar.async_get(hass).async_create("Fixture area")
    registry.async_update_entity(
        old_entity.entity_id,
        name="User event name",
        icon="mdi:door",
        area_id=area.id,
        disabled_by=RegistryEntryDisabler.USER,
    )
    registry.async_update_entity_options(
        old_entity.entity_id, "event", {"fixture_option": "kept"}
    )

    await async_migrate_entry(hass, entry)

    migrated = registry.async_get(old_entity.entity_id)
    assert migrated is not None
    assert migrated.name == "User event name"
    assert migrated.icon == "mdi:door"
    assert migrated.area_id == area.id
    assert migrated.disabled_by is RegistryEntryDisabler.USER
    assert migrated.options["event"] == {"fixture_option": "kept"}


async def test_migration_succeeds_when_no_old_registry_entry_exists(
    hass: HomeAssistant,
) -> None:
    entry = _config_entry(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.version == 2
    assert er.async_get(hass).entities.get_entries_for_config_entry_id(
        entry.entry_id
    ) == []


async def test_migration_leaves_entry_without_device_link_unchanged(
    hass: HomeAssistant,
) -> None:
    entry = _config_entry(hass)
    old_entity = _entity(hass, entry, "Front door_event")

    assert await async_migrate_entry(hass, entry)

    unchanged = er.async_get(hass).async_get(old_entity.entity_id)
    assert unchanged is not None
    assert unchanged.unique_id == "Front door_event"
    assert entry.version == 2


async def test_migration_leaves_ambiguous_sector_identifiers_unchanged(
    hass: HomeAssistant,
) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_A", "LOCK_B")
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )

    assert await async_migrate_entry(hass, entry)

    unchanged = er.async_get(hass).async_get(old_entity.entity_id)
    assert unchanged is not None
    assert unchanged.unique_id == "Front door_event"


async def test_migration_leaves_target_id_collision_unchanged(
    hass: HomeAssistant,
) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )
    target_entity = _entity(
        hass, entry, "LOCK_SERIAL_event", domain="event"
    )

    assert await async_migrate_entry(hass, entry)

    registry = er.async_get(hass)
    assert registry.async_get(old_entity.entity_id).unique_id == "Front door_event"
    assert registry.async_get(target_entity.entity_id).unique_id == "LOCK_SERIAL_event"


async def test_migration_does_not_change_other_platform_unique_ids(
    hass: HomeAssistant,
) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    old_event = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )
    sensor = _entity(
        hass,
        entry,
        "Front door_event",
        domain="sensor",
        device_id=device_id,
    )
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other fixture panel",
        version=1,
        data={"email": "other@example.test", "password": "fake-test-password"},
    )
    other_entry.add_to_hass(hass)
    other_device_id = _device(hass, other_entry, "OTHER_LOCK")
    other_event = _entity(
        hass, other_entry, "Other door_event", device_id=other_device_id
    )

    await async_migrate_entry(hass, entry)

    registry = er.async_get(hass)
    assert registry.async_get(old_event.entity_id).unique_id == "LOCK_SERIAL_event"
    assert registry.async_get(sensor.entity_id).unique_id == "Front door_event"
    assert registry.async_get(other_event.entity_id).unique_id == "Other door_event"
    assert other_entry.version == 1


async def test_migration_is_safe_to_call_repeatedly(hass: HomeAssistant) -> None:
    entry = _config_entry(hass)
    device_id = _device(hass, entry, "LOCK_SERIAL")
    old_entity = _entity(
        hass, entry, "Front door_event", device_id=device_id
    )
    registry = er.async_get(hass)

    assert await async_migrate_entry(hass, entry)
    after_first_run = registry.async_get(old_entity.entity_id)
    assert after_first_run is not None

    assert await async_migrate_entry(hass, entry)
    after_second_run = registry.async_get(old_entity.entity_id)

    assert after_second_run == after_first_run
    assert after_second_run.unique_id == "LOCK_SERIAL_event"
