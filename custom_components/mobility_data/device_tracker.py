"""Device trackers of mobility feeds."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_FEED_TYPE, FeedType
from .gbfs.device_tracker import (
    async_setup_device_trackers as async_setup_gbfs_device_trackers,
)
from .gtfs.device_tracker import (
    async_setup_device_trackers as async_setup_gtfs_device_trackers,
)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the trackers of the entry's feed."""
    if entry.data[CONF_FEED_TYPE] == FeedType.GBFS:
        async_setup_gbfs_device_trackers(entry, async_add_entities)
    else:
        async_setup_gtfs_device_trackers(entry, async_add_entities)
