"""The MobilityData (GTFS & GBFS) integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ENTITY_ID, CONF_RADIUS, CONF_ZONE, Platform
from homeassistant.core import HomeAssistant, callback

from .circles import on_demand_unique_id, tracker_unique_id, zone_radius
from .client import async_create_client
from .const import CONF_FEED_TYPE, FeedType
from .gbfs import async_setup_gbfs_entry
from .gbfs.const import DEFAULT_AREA_RADIUS, SUBENTRY_TYPE_AREA
from .gtfs import async_open_gtfs_feed, async_setup_gtfs_entry
from .gtfs.const import (
    CONF_FEED_ID,
    CONF_ROUTE_IDS,
    CONF_STATIC_FEED_ID,
    DEFAULT_RADIUS,
    SUBENTRY_TYPE_ON_DEMAND,
)

# The platforms with entities of each feed type.
PLATFORMS: dict[FeedType, list[Platform]] = {
    FeedType.GBFS: [Platform.DEVICE_TRACKER, Platform.GEO_LOCATION, Platform.SENSOR],
    FeedType.GTFS: [Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER, Platform.SENSOR],
}


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an entry saved by an older version of the integration.

    Config entry minor version 2 turns zone circles into tracker circles
    following the zone. Home Assistant itself refuses an entry saved by a
    newer major version.
    """
    if entry.minor_version < 2:
        _async_migrate_zone_circles(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


@callback
def _async_migrate_zone_circles(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Turn each zone circle into a tracker circle following the zone.

    Its radius is the zone's now, so nothing changes until another is
    picked; a zone that is gone, or has no radius above 0, gives the
    default radius of the subentry's type. The zone is then followed as
    any tracker is: one gone leaves the circle unavailable until another is
    picked. The title and the subentry's other data stay. The unique ID
    becomes the one a tracker circle of that data gets, unless another
    subentry already has it: Home Assistant refuses a second, and an old
    unique ID only weakens duplicate detection. Only areas and on-demand
    service ever followed a zone; a subentry of another type is left as it
    is.
    """
    for subentry in list(entry.subentries.values()):
        if CONF_ZONE not in subentry.data:
            continue
        if subentry.subentry_type == SUBENTRY_TYPE_AREA:
            default_radius: float = DEFAULT_AREA_RADIUS
        elif subentry.subentry_type == SUBENTRY_TYPE_ON_DEMAND:
            default_radius = DEFAULT_RADIUS
        else:
            continue
        zone_id: str = subentry.data[CONF_ZONE]
        # Kept even outside the radius field's range: clamping it would
        # change what the circle covers.
        radius = zone_radius(hass, zone_id)
        circle = {
            CONF_ENTITY_ID: zone_id,
            CONF_RADIUS: default_radius if radius is None else radius,
        }
        data = {
            **{key: value for key, value in subentry.data.items() if key != CONF_ZONE},
            **circle,
        }
        unique_id: str | None = (
            on_demand_unique_id(circle, data[CONF_ROUTE_IDS])
            if subentry.subentry_type == SUBENTRY_TYPE_ON_DEMAND
            else tracker_unique_id(circle)
        )
        if any(
            other.unique_id == unique_id
            for other in entry.subentries.values()
            if other.subentry_id != subentry.subentry_id
        ):
            unique_id = subentry.unique_id
        hass.config_entries.async_update_subentry(
            entry, subentry, data=data, unique_id=unique_id
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a feed from a config entry."""
    feed_type = FeedType(entry.data[CONF_FEED_TYPE])
    if feed_type is FeedType.GBFS:
        await async_setup_gbfs_entry(hass, entry)
    else:
        async_setup_gtfs_entry(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS[feed_type])
    if feed_type is FeedType.GTFS:
        # After the platforms: they add entities once the feed is open.
        async_open_gtfs_feed(hass, entry)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when the entry or its subentries change.

    That is a subentry added, removed or reconfigured (an area moved or given
    another tracker or zone), a GBFS system's URL reconfigured and a GTFS
    feed's API key replaced. The reload also starts or stops vehicle
    polling, which only areas need.
    """
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, PLATFORMS[FeedType(entry.data[CONF_FEED_TYPE])]
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the schedule index of a removed GTFS feed; a GBFS system has none."""
    if entry.data.get(CONF_FEED_TYPE) != FeedType.GTFS:
        return
    # A catalog feed's index is named by its id, a URL feed's by the id the
    # library made from its URL.
    await async_create_client(hass).purge_cache(
        entry.data.get(CONF_FEED_ID) or entry.data[CONF_STATIC_FEED_ID]
    )
