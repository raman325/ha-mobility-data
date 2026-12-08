"""Device trackers of mobility feeds."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .gtfs.device_tracker import async_setup_device_trackers

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the trackers of the entry's feed: only GTFS feeds have any."""
    async_setup_device_trackers(entry, async_add_entities)
