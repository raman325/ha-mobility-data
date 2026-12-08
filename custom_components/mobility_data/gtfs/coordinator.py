"""Coordinators of a GTFS feed: its schedule, and its departures."""

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import math
import sqlite3
from typing import Any, override

from aiomobilitydatabase import EntityType, MobilityDatabaseError
from aiomobilitydatabase.feeds import (
    ArrivalsQuery,
    StopArrival,
    TransitFeedHandle,
    TripQuery,
    UpcomingTrip,
)

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.client import failure_text
from custom_components.mobility_data.const import DOMAIN

from .const import (
    CONF_DESTINATION_STOP_IDS,
    CONF_HEADSIGNS,
    CONF_ORIGIN_STOP_IDS,
    CONF_ROUTE_IDS,
    CONF_STOP_IDS,
    DEPARTURES,
    REALTIME_INTERVAL,
    SCHEDULE_INTERVAL,
    STATIC_RETRY_INTERVAL,
    STATIC_UPDATE_INTERVAL,
    SUBENTRY_TYPE_STOP,
    SUBENTRY_TYPE_TRIP,
)
from .feed import async_open_feed

_LOGGER = logging.getLogger(__name__)

# How long after a departure leaves the board is polled again.
_PASSED = timedelta(seconds=1)
# A board's departure, or a trip's.
type Departure = StopArrival | UpcomingTrip


@dataclass(frozen=True, kw_only=True)
class GtfsRuntimeData:
    """A GTFS feed's coordinators."""

    static: GtfsStaticCoordinator
    realtime: GtfsRealtimeCoordinator


type GtfsConfigEntry = ConfigEntry[GtfsRuntimeData]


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
        # A feed the library refuses (ValueError) or a disk or index error (a
        # full disk, say) fails this try like a download error, instead of
        # logging a traceback every time; the flow's build fails on the same.
        except (MobilityDatabaseError, ValueError, OSError, sqlite3.Error) as err:
            # A refusal (401/403) is a failed update too, never a reauth:
            # neither the schedule's download nor the catalog export carries
            # a catalog feed's API key (only its realtime feeds take it), and
            # a feed added by URL has no key to replace. The coordinator's
            # log line names the feed (its entry title).
            raise UpdateFailed(
                f"Error updating the GTFS schedule: {failure_text(err)}"
            ) from err
        return handle

    @override
    async def async_shutdown(self) -> None:
        """Stop refreshing, then the departures' polls, then close the feed."""
        await super().async_shutdown()
        # A poll still running would read the closed feed.
        await self.config_entry.runtime_data.realtime.async_shutdown()
        if (handle := self.data_or_none) is not None:
            handle.close()


@dataclass(frozen=True, kw_only=True)
class GtfsRealtimeData:
    """One poll of a feed: each board's and trip's departures, by subentry ID."""

    departures: dict[str, Sequence[Departure]]


def board_filter(ids: Sequence[str]) -> Sequence[str] | None:
    """Return a stored filter as a query takes it: none stored means all, None.

    The library reads an empty filter as matching nothing.
    """
    return ids or None


def subentries_of_type(entry: ConfigEntry, subentry_type: str) -> list[ConfigSubentry]:
    """Return the entry's subentries of one type."""
    return [
        subentry
        for subentry in entry.subentries.values()
        if subentry.subentry_type == subentry_type
    ]


class GtfsRealtimeCoordinator(DataUpdateCoordinator[GtfsRealtimeData]):
    """Poll a feed's departures once its schedule is open.

    Every minute when the feed has a realtime source, else every 5 minutes;
    and sooner when a board's first departure leaves before then.
    """

    config_entry: GtfsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GtfsConfigEntry,
        static: GtfsStaticCoordinator,
    ) -> None:
        """Initialize the coordinator; it polls once the schedule opens."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.title} departures",
            update_interval=None,
        )
        self.static = static
        # The realtime layers the feed can fetch, known once it opens.
        self.layers: frozenset[EntityType] = frozenset()
        self._interval = SCHEDULE_INTERVAL
        self._started = False
        self._when_ready: list[CALLBACK_TYPE] = []
        # The task running a poll, while one runs.
        self._poll: asyncio.Task[Any] | None = None

    @callback
    def async_when_ready(self, action: CALLBACK_TYPE) -> None:
        """Run an action once the feed is open and was first polled.

        Platforms add their entities then: which ones a feed has depends on
        its realtime layers. They are set up before the feed starts opening.
        """
        self._when_ready.append(action)

    @callback
    def async_static_updated(self) -> None:
        """Start polling once the schedule opens; tell entities it changed."""
        if self._started:
            self.async_update_listeners()
            return
        if (handle := self.static.data_or_none) is None:
            return
        self._started = True
        self.layers = handle.realtime_layers
        self._interval = REALTIME_INTERVAL if self.layers else SCHEDULE_INTERVAL
        self.config_entry.async_create_background_task(
            self.hass, self._async_start(), f"{DOMAIN} poll {self.config_entry.title}"
        )

    async def _async_start(self) -> None:
        """Poll the first time, then add the entities."""
        self.update_interval = self._interval
        await self.async_refresh()
        for action in self._when_ready:
            action()
        self._when_ready.clear()

    @property
    def handle(self) -> TransitFeedHandle:
        """Return the open feed."""
        return self.static.data

    @override
    async def async_shutdown(self) -> None:
        """Stop polling, and end a poll that is running.

        Its reads would fail once the feed closes, which comes next.
        """
        await super().async_shutdown()
        if (poll := self._poll) is not None:
            poll.cancel()
            await asyncio.wait([poll])

    @override
    async def _async_update_data(self) -> GtfsRealtimeData:
        """Read each board's next departures."""
        self._poll = asyncio.current_task()
        try:
            return await self._async_poll()
        finally:
            self._poll = None

    async def _async_poll(self) -> GtfsRealtimeData:
        """Read each board's next departures, and when to poll again."""
        self.update_interval = self._interval
        departures = await self._async_departures()
        departures.update(await self._async_trips())
        self._poll_again_by(
            first
            for rows in departures.values()
            if rows and (first := rows[0].effective_departure) is not None
        )
        return GtfsRealtimeData(departures=departures)

    async def _async_departures(self) -> dict[str, Sequence[Departure]]:
        """Read the next departures of each stop board."""
        boards = subentries_of_type(self.config_entry, SUBENTRY_TYPE_STOP)
        if not boards:
            return {}
        results = await self.handle.get_arrivals(
            [
                ArrivalsQuery(
                    stop_ids=board.data[CONF_STOP_IDS],
                    route_ids=board_filter(board.data[CONF_ROUTE_IDS]),
                    headsigns=board_filter(board.data[CONF_HEADSIGNS]),
                    limit=DEPARTURES,
                )
                for board in boards
            ],
            with_vehicles=EntityType.VEHICLE_POSITIONS in self.layers,
            with_alerts=EntityType.SERVICE_ALERTS in self.layers,
        )
        return {
            board.subentry_id: rows for board, rows in zip(boards, results, strict=True)
        }

    async def _async_trips(self) -> dict[str, Sequence[Departure]]:
        """Read the next departures of each trip, station to station.

        The library asks for each pair of the stations' platforms and merges
        the answers: a boarding reaching several destination platforms is
        one row, its earliest arrival.
        """
        trips = subentries_of_type(self.config_entry, SUBENTRY_TYPE_TRIP)
        if not trips:
            return {}
        results = await self.handle.get_upcoming_trips(
            [
                TripQuery(
                    origin_stop_ids=trip.data[CONF_ORIGIN_STOP_IDS],
                    destination_stop_ids=trip.data[CONF_DESTINATION_STOP_IDS],
                    limit=DEPARTURES,
                )
                for trip in trips
            ],
            with_vehicles=EntityType.VEHICLE_POSITIONS in self.layers,
            with_alerts=EntityType.SERVICE_ALERTS in self.layers,
        )
        return {
            trip.subentry_id: rows for trip, rows in zip(trips, results, strict=True)
        }

    def _poll_again_by(self, changes: Iterable[datetime]) -> None:
        """Poll again just after the first change, if sooner than the interval."""
        if (first := min(changes, default=None)) is None:
            return
        wait = math.ceil((first - dt_util.utcnow()).total_seconds())
        self.update_interval = min(
            self._interval, max(timedelta(seconds=wait), timedelta()) + _PASSED
        )
