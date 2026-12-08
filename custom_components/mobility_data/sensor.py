"""Sensors of mobility feeds."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_FEED_TYPE, FeedType
from .gbfs.sensor import async_setup_sensors as async_setup_gbfs_sensors
from .gtfs.sensor import async_setup_sensors as async_setup_gtfs_sensors

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of the entry's feed."""
    if entry.data[CONF_FEED_TYPE] == FeedType.GBFS:
        await async_setup_gbfs_sensors(hass, entry, async_add_entities)
    else:
        async_setup_gtfs_sensors(entry, async_add_entities)
