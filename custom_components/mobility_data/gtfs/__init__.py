"""GTFS feeds: transit schedules and their realtime updates."""

from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import DOMAIN

from .coordinator import GtfsConfigEntry, GtfsStaticCoordinator


async def async_setup_gtfs_entry(hass: HomeAssistant, entry: GtfsConfigEntry) -> None:
    """Keep the coordinator, and open the feed without waiting for it.

    Opening can mean downloading and indexing a large schedule.
    """
    coordinator = GtfsStaticCoordinator(hass, entry)
    entry.runtime_data = coordinator
    # A coordinator only schedules refreshes while it has a listener; this one
    # keeps the daily schedule check going whether or not entities listen.
    entry.async_on_unload(coordinator.async_add_listener(lambda: None))
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} open {entry.title}"
    )
