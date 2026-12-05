"""Sensors of mobility feeds."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .gbfs.sensor import async_setup_sensors as async_setup_gbfs_sensors

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of the entry's feed."""
    await async_setup_gbfs_sensors(hass, entry, async_add_entities)
