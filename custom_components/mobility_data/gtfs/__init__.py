"""GTFS feeds: transit schedules and their realtime updates."""

from homeassistant.core import HomeAssistant, callback

from custom_components.mobility_data.const import DOMAIN

from .coordinator import (
    GtfsConfigEntry,
    GtfsRealtimeCoordinator,
    GtfsRuntimeData,
    GtfsStaticCoordinator,
)


@callback
def async_setup_gtfs_entry(hass: HomeAssistant, entry: GtfsConfigEntry) -> None:
    """Keep the coordinators; departures are polled once the feed is open."""
    static = GtfsStaticCoordinator(hass, entry)
    realtime = GtfsRealtimeCoordinator(hass, entry, static)
    entry.runtime_data = GtfsRuntimeData(static=static, realtime=realtime)
    # A coordinator only schedules refreshes while it has a listener; this one
    # keeps the daily schedule check going whether or not entities listen.
    entry.async_on_unload(static.async_add_listener(realtime.async_static_updated))


@callback
def async_open_gtfs_feed(hass: HomeAssistant, entry: GtfsConfigEntry) -> None:
    """Open the feed without waiting for it.

    Opening can mean downloading and indexing a large schedule.
    """
    entry.async_create_background_task(
        hass, entry.runtime_data.static.async_refresh(), f"{DOMAIN} open {entry.title}"
    )
