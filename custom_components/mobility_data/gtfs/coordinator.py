"""Coordinator keeping a GTFS feed's schedule."""

import logging
import sqlite3
from typing import override

from aiomobilitydatabase import MobilityDatabaseError
from aiomobilitydatabase.feeds import TransitFeedHandle

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import STATIC_RETRY_INTERVAL, STATIC_UPDATE_INTERVAL
from .feed import async_open_feed

_LOGGER = logging.getLogger(__name__)

type GtfsConfigEntry = ConfigEntry[GtfsStaticCoordinator]


class GtfsStaticCoordinator(DataUpdateCoordinator[TransitFeedHandle]):
    """Open a GTFS feed, then check its schedule for a new dataset daily.

    The data is the feed's handle. Until the feed opens, it is tried again
    every ``STATIC_RETRY_INTERVAL``.
    """

    config_entry: GtfsConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: GtfsConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=config_entry.title,
            update_interval=STATIC_RETRY_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> TransitFeedHandle:
        """Open the feed, or rebuild its index when the schedule changed."""
        handle = self.data_or_none
        try:
            if handle is None:
                handle = await async_open_feed(self.hass, self.config_entry.data)
                self.update_interval = STATIC_UPDATE_INTERVAL
            else:
                await handle.refresh_static()
        # A disk or index error (a full disk, say) fails this try like a
        # download error, instead of logging a traceback every time.
        except (MobilityDatabaseError, OSError, sqlite3.Error) as err:
            raise UpdateFailed(f"Error updating the GTFS schedule: {err}") from err
        return handle

    @override
    async def async_shutdown(self) -> None:
        """Stop refreshing and close the feed."""
        await super().async_shutdown()
        if (handle := self.data_or_none) is not None:
            handle.close()
