"""Coordinators of a GTFS feed: its schedule; its departures, windows and alerts."""

import asyncio
from collections.abc import Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, auto
import logging
import math
import sqlite3
from typing import Any, override

from aiomobilitydatabase import (
    Circle,
    EntityType,
    GtfsRtFeed,
    MobilityDatabaseError,
    MobilityDatabaseNotFoundError,
)
from aiomobilitydatabase.feeds import (
    AlertsQuery,
    ArrivalsQuery,
    FeedParseError,
    OnDemandWindow,
    PublicCatalogParseError,
    ServiceAlert,
    SourceAuthenticationError,
    SourceConnectionError,
    StaticDataInterruptedError,
    StaticDataUnavailableError,
    StationGroup,
    StopArrival,
    TransitFeedHandle,
    TripQuery,
    UpcomingTrip,
    WrongFeedTypeError,
    feed_url_problem,
    takes_api_key,
)

from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import TrackStates, async_track_state_change_filtered
from homeassistant.helpers.update_coordinator import (
    REQUEST_REFRESH_DEFAULT_COOLDOWN,
    REQUEST_REFRESH_DEFAULT_IMMEDIATE,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.client import async_create_client, failure_text
from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.zones import (
    CircleKind,
    circle_kind,
    followed_entity_id,
    subentry_circle,
)

from .const import (
    CONF_DESTINATION_STOP_IDS,
    CONF_FEED_ID,
    CONF_HEADSIGNS,
    CONF_MAX_STATIONS,
    CONF_ORIGIN_STOP_IDS,
    CONF_ROUTE_IDS,
    CONF_STOP_IDS,
    DEPARTURES,
    REALTIME_INTERVAL,
    SCHEDULE_INTERVAL,
    STATIC_RETRY_INTERVAL,
    STATIC_UPDATE_INTERVAL,
    SUBENTRY_TYPE_NEARBY,
    SUBENTRY_TYPE_ON_DEMAND,
    SUBENTRY_TYPE_STOP,
    SUBENTRY_TYPE_TRIP,
    WINDOWS,
)
from .feed import async_open_feed
from .repairs import (
    async_set_feed_unavailable_issue,
    async_set_realtime_auth_issue,
    async_set_stop_missing_issue,
)

_LOGGER = logging.getLogger(__name__)

# How long after a departure leaves the board is polled again.
_PASSED = timedelta(seconds=1)
# A board's departure, or a trip's.
type Departure = StopArrival | UpcomingTrip

# Each realtime layer, as logs name it.
_LAYER_NAMES = {
    EntityType.TRIP_UPDATES: "Trip updates",
    EntityType.VEHICLE_POSITIONS: "Vehicle positions",
    EntityType.SERVICE_ALERTS: "Service alerts",
}


@dataclass(frozen=True, kw_only=True)
class GtfsRuntimeData:
    """A GTFS feed's coordinators."""

    static: GtfsStaticCoordinator
    realtime: GtfsRealtimeCoordinator


type GtfsConfigEntry = ConfigEntry[GtfsRuntimeData]


def _lasting_reason(err: Exception) -> str | None:
    """Say why a schedule fails until the catalog, a source or the data changes.

    None for a failure that passes, an interrupted build among them (it is
    a missing hosted copy too), and an export that can't be read
    (``PublicCatalogParseError``, a ``FeedParseError``): MobilityData
    republishes it.
    """
    if isinstance(err, (StaticDataInterruptedError, PublicCatalogParseError)):
        return None
    if isinstance(err, MobilityDatabaseNotFoundError):
        return "The catalog no longer lists the feed"
    if isinstance(err, WrongFeedTypeError):
        # A GBFS system's id, or a GTFS Realtime feed's.
        return "The catalog now lists the feed as another kind of feed"
    if isinstance(err, (StaticDataUnavailableError, SourceAuthenticationError)):
        return failure_text(err)
    if isinstance(err, SourceConnectionError) and _refused_before_request(err):
        # A malformed hosted copy's URL, until the catalog changes; a feed
        # added by URL, until the user changes it.
        return failure_text(err)
    if isinstance(err, FeedParseError):
        # The dataset stays unreadable until the producer publishes another.
        return f"The schedule can't be read: {err}"
    return None


def _refused_before_request(err: SourceConnectionError) -> bool:
    """Whether the library refused the URL before making any request.

    Such a refusal has no HTTP status, and its URL is one the library
    won't fetch: one that doesn't parse (no ``url``) or one
    ``feed_url_problem`` refuses, such as an ``ftp://`` URL. A failure to
    reach a source has no status either, but a URL it fetches. A URL
    refused only for its credentials can't be told apart: the error's
    ``url`` is given without them.
    """
    return err.status is None and (
        err.url is None or feed_url_problem(err.url) is not None
    )


class GtfsStaticCoordinator(DataUpdateCoordinator[TransitFeedHandle]):
    """Open a GTFS feed, then check its schedule for a new dataset daily.

    The data is the feed's handle. A failure that passes is tried again
    after ``STATIC_RETRY_INTERVAL``; one that lasts raises the
    ``feed_unavailable`` issue and is tried again daily, the boards keeping
    the schedule they have. Each time the schedule opens or updates, the
    boards and trips whose stops are gone from it are found.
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
        # The boards and trips whose stops are gone, by subentry ID.
        self.missing: frozenset[str] = frozenset()
        # The client the feed opens with, which its listing checks read the
        # catalog export through.
        self._client = async_create_client(hass)

    @override
    async def _async_update_data(self) -> TransitFeedHandle:
        """Open the feed, or rebuild its index when the schedule changed."""
        handle = self.data_or_none
        try:
            if handle is None:
                handle = await async_open_feed(
                    self.hass, self.config_entry.data, client=self._client
                )
            else:
                # A catalog feed's listing is read first: lasting when the
                # catalog dropped the feed or its copy, or lists its id as
                # another kind of feed, the old schedule serving the boards
                # meanwhile. A feed added by URL has no listing.
                try:
                    await handle.refresh_static(check_listing=True)
                finally:
                    # Drops the parsed export the listing was read from now,
                    # as the open did, rather than when its freshness ends.
                    await self._client.close()
        # A feed the library refuses (ValueError) or a disk or index error (a
        # full disk, say) fails this try like a download error, instead of
        # logging a traceback every time; the flow's build fails on the same.
        except (MobilityDatabaseError, ValueError, OSError, sqlite3.Error) as err:
            # A refusal (401/403) is a failed update too, never a reauth:
            # neither the schedule's download nor the catalog export carries
            # a catalog feed's API key (only its realtime feeds take it), and
            # a feed added by URL has no key to replace. The coordinator's
            # log line names the feed (its entry title).
            if (reason := _lasting_reason(err)) is not None:
                async_set_feed_unavailable_issue(self.hass, self.config_entry, reason)
                self.update_interval = STATIC_UPDATE_INTERVAL
            else:
                self.update_interval = STATIC_RETRY_INTERVAL
            raise UpdateFailed(
                f"Error updating the GTFS schedule: {failure_text(err)}"
            ) from err
        async_set_feed_unavailable_issue(self.hass, self.config_entry, None)
        self.update_interval = STATIC_UPDATE_INTERVAL
        self._async_check_stops(handle)
        return handle

    @callback
    def _async_check_stops(self, handle: TransitFeedHandle) -> None:
        """Find the boards and trips whose stops are gone; raise their issues.

        A board is missing when all its stops are gone, a trip when all the
        stops of either end are.
        """
        stops = handle.stops_by_id
        missing: set[str] = set()
        for subentry_id, subentry in self.config_entry.subentries.items():
            if subentry.subentry_type == SUBENTRY_TYPE_STOP:
                ends = [subentry.data[CONF_STOP_IDS]]
            elif subentry.subentry_type == SUBENTRY_TYPE_TRIP:
                ends = [
                    subentry.data[CONF_ORIGIN_STOP_IDS],
                    subentry.data[CONF_DESTINATION_STOP_IDS],
                ]
            else:
                continue
            if any(stops.keys().isdisjoint(end) for end in ends):
                missing.add(subentry_id)
            async_set_stop_missing_issue(
                self.hass, self.config_entry, subentry, subentry_id in missing
            )
        self.missing = frozenset(missing)

    @override
    async def async_shutdown(self) -> None:
        """Stop refreshing, then the departures' polls, then close the feed."""
        await super().async_shutdown()
        # A poll still running would read the closed feed.
        await self.config_entry.runtime_data.realtime.async_shutdown()
        if (handle := self.data_or_none) is not None:
            handle.close()
        # A listing check still reading the export keeps nothing then.
        await self._client.close()


@dataclass(frozen=True, kw_only=True)
class OnDemandRead:
    """The windows of on-demand service in a circle, and the circle read.

    No circle when its zone is gone or its tracker has no position.
    """

    circle: Circle | None
    windows: Sequence[OnDemandWindow]


@dataclass(frozen=True, kw_only=True)
class KeptStation:
    """A station a nearby board keeps: all its boarding stops, and how far it is.

    ``distance_m`` is the library's: from the tracker to the station's
    nearest boarding stop inside the board's circle, in meters.
    """

    station: StationGroup
    distance_m: float


@dataclass(frozen=True, kw_only=True)
class NearbyRead:
    """The stations a nearby board keeps around its tracker, nearest first.

    No circle when the tracker has no position; no stations when none is in
    range of it.
    """

    circle: Circle | None
    stations: Sequence[KeptStation]

    @property
    def station_ids(self) -> frozenset[str]:
        """Return the ids of the stations kept."""
        return frozenset(kept.station.id for kept in self.stations)

    @property
    def stop_ids(self) -> tuple[str, ...]:
        """Return every boarding stop of the stations kept, nearest station first."""
        return tuple(
            stop_id for kept in self.stations for stop_id in kept.station.stop_ids
        )

    def needs_read(self, read_for: frozenset[str]) -> bool:
        """Return if the stations kept now need their departures read.

        They do when there are some, other than the stations ``read_for``.
        None kept (no position, or no station in range) needs nothing: the
        board's rows are hidden until it keeps some again.
        """
        return bool(self.station_ids) and self.station_ids != read_for


def nearby_signal(subentry_id: str) -> str:
    """Return the signal telling a nearby board's entities its stations moved."""
    return f"{DOMAIN}_nearby_{subentry_id}"


def nearby_read(
    hass: HomeAssistant, handle: TransitFeedHandle, board: ConfigSubentry
) -> NearbyRead:
    """Return the stations near a nearby board's tracker now.

    Those with a boarding stop in the board's circle, nearest first (ties by
    station id), as many as the board keeps; each with all its boarding
    stops, as a stop board has. Read from the schedule in memory: nothing is
    fetched.
    """
    if (circle := subentry_circle(hass, board)) is None:
        return NearbyRead(circle=None, stations=())
    near = handle.stations_near(circle, limit=board.data[CONF_MAX_STATIONS])
    whole = handle.stations_by_id
    return NearbyRead(
        circle=circle,
        stations=tuple(
            KeptStation(station=whole[nearby.station.id], distance_m=nearby.distance_m)
            for nearby in near
        ),
    )


@dataclass(frozen=True, kw_only=True)
class GtfsRealtimeData:
    """One poll of a feed, by subentry ID.

    Each board's and trip's departures and the alerts that apply to it, and
    each on-demand service's windows; the feed's alerts, None without a
    service alerts source. Alerts keep every period, active now or not.
    ``nearby_station_ids`` are the stations each nearby board's departures
    and alerts were read for.
    """

    departures: dict[str, Sequence[Departure]]
    board_alerts: dict[str, Sequence[ServiceAlert]]
    on_demand: dict[str, OnDemandRead]
    alerts: Sequence[ServiceAlert] | None
    nearby_station_ids: dict[str, frozenset[str]]


def board_filter(ids: Sequence[str]) -> Sequence[str] | None:
    """Return a stored filter as a query takes it: none stored means all, None.

    The library reads an empty filter as matching nothing.
    """
    return ids or None


def of_type(
    subentries: Iterable[ConfigSubentry], subentry_type: str
) -> list[ConfigSubentry]:
    """Return the subentries of one type."""
    return [
        subentry for subentry in subentries if subentry.subentry_type == subentry_type
    ]


def subentries_of_type(entry: ConfigEntry, subentry_type: str) -> list[ConfigSubentry]:
    """Return the entry's subentries of one type."""
    return of_type(entry.subentries.values(), subentry_type)


class Refusal(Enum):
    """What a realtime source refusing requests (401 or 403) calls for."""

    # The catalog feed's API key went to the source and was refused: the poll
    # fails, asking for a new key.
    KEY_REFUSED = auto()
    # The source takes a key and the catalog feed has none stored: one is
    # asked for, and the poll succeeds.
    NO_KEY = auto()
    # Credentials in a realtime URL the user entered were refused: the
    # repair issue is raised, and the poll fails until they're fixed.
    CREDENTIALS_REFUSED = auto()
    # Nothing the entry has, or a new key, would change it: the repair issue
    # is raised, and the poll succeeds.
    ISSUE = auto()


def source_refusal(
    entry: ConfigEntry, feed: GtfsRtFeed, error: SourceAuthenticationError
) -> Refusal:
    """Decide what a realtime source refusing requests calls for.

    A key only helps a catalog feed's source that takes one: it is asked
    for when the stored one was sent and refused, or none is stored. A key
    stored but never sent (a redirect to another origin shed it) can't be
    fixed by a new one, nor can a source that takes none. A feed added by
    its URLs has no reauth: its refused URL credentials fail the poll, and
    anything else it refuses only raises the issue.
    """
    if CONF_FEED_ID not in entry.data:
        return Refusal.CREDENTIALS_REFUSED if error.credentials_sent else Refusal.ISSUE
    if not takes_api_key(feed):
        return Refusal.ISSUE
    if error.credentials_sent:
        return Refusal.KEY_REFUSED
    if not entry.data.get(CONF_API_KEY):
        return Refusal.NO_KEY
    return Refusal.ISSUE


class GtfsRealtimeCoordinator(DataUpdateCoordinator[GtfsRealtimeData]):
    """Poll a feed's departures once its schedule is open.

    Every minute when the feed has a realtime source, else every 5 minutes;
    and sooner when a board's first departure leaves, or on-demand service's
    first window opens or closes, before then. On-demand service is read
    again when its zone or tracker moves, and a nearby board when its
    tracker moves to other stations: each at once, or once the refresh
    cooldown (10 s) ends, even when a poll was running at the move.
    """

    config_entry: GtfsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GtfsConfigEntry,
        static: GtfsStaticCoordinator,
    ) -> None:
        """Initialize the coordinator; it polls once the schedule opens."""
        # The debouncer of refresh requests, HA's default one (the
        # coordinator sets its function), kept to ask it again as a poll
        # ends (see _async_read_again_if_stale).
        requests: Debouncer[Coroutine[Any, Any, None]] = Debouncer(
            hass,
            _LOGGER,
            cooldown=REQUEST_REFRESH_DEFAULT_COOLDOWN,
            immediate=REQUEST_REFRESH_DEFAULT_IMMEDIATE,
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.title} departures",
            update_interval=None,
            request_refresh_debouncer=requests,
        )
        self._requests = requests
        self.static = static
        # The realtime layers the feed can fetch, known once it opens.
        self.layers: frozenset[EntityType] = frozenset()
        self._interval = SCHEDULE_INTERVAL
        self._started = False
        self._when_ready: list[CALLBACK_TYPE] = []
        # The task running a poll's reads, while one runs.
        self._poll: asyncio.Task[GtfsRealtimeData] | None = None
        # Whether a refresh was asked for while the poll running reads.
        self._asked_while_polling = False
        # The realtime layers whose last fetch failed, as last logged.
        self._down: set[EntityType] = set()
        # The stations each nearby board keeps now, by subentry ID: kept at
        # each poll, and again whenever a board's tracker moves.
        self.nearby: dict[str, NearbyRead] = {}
        # The routes serving both ends of each trip, by subentry ID: they
        # scope its alerts, and are read again when the schedule updates. A
        # trip reconfigured reloads the entry, starting this afresh.
        self._trip_routes: dict[str, list[str]] = {}
        # Counts the schedule's opens and updates, so that routes read across
        # one aren't kept.
        self._schedule_generation = 0

    @callback
    def async_when_ready(self, action: CALLBACK_TYPE) -> None:
        """Run an action once the feed is open and was first polled.

        Platforms add their entities then: which ones a feed has depends on
        its realtime layers. They are set up before the feed starts opening.
        """
        self._when_ready.append(action)

    @callback
    def async_static_updated(self) -> None:
        """Start polling once the schedule opens; poll again when it changes."""
        self._schedule_generation += 1
        self._trip_routes.clear()
        if self._started:
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_request_refresh(),
                f"{DOMAIN} poll {self.config_entry.title}",
            )
            return
        if (handle := self.static.data_or_none) is None:
            return
        self._started = True
        self.layers = handle.realtime_layers
        self._interval = REALTIME_INTERVAL if self.layers else SCHEDULE_INTERVAL
        self.config_entry.async_create_background_task(
            self.hass, self._async_start(), f"{DOMAIN} poll {self.config_entry.title}"
        )

    @callback
    def _async_follow_circles(self) -> None:
        """Follow the zones and trackers that move circles.

        On-demand service's circles, and nearby boards' trackers. A tracker
        that lists only the zones it's in is placed at one of them, so a
        tracker circle also follows every zone.
        """
        followers = [
            *subentries_of_type(self.config_entry, SUBENTRY_TYPE_ON_DEMAND),
            *subentries_of_type(self.config_entry, SUBENTRY_TYPE_NEARBY),
        ]
        followed = {
            entity_id
            for follower in followers
            if (entity_id := followed_entity_id(follower)) is not None
        }
        if not followed:
            return
        domains = (
            {ZONE_DOMAIN}
            if any(
                circle_kind(follower) is CircleKind.TRACKER for follower in followers
            )
            else set()
        )
        tracked = async_track_state_change_filtered(
            self.hass,
            TrackStates(False, followed, domains),
            self._async_followed_changed,
        )
        self.config_entry.async_on_unload(tracked.async_remove)

    @callback
    def _async_followed_changed(self, event: Event[EventStateChangedData]) -> None:
        """Read again when on-demand service's circle or a board's stations moved.

        Other changes (who is in a zone, a tracker's battery, a zone the
        tracker isn't placed in) don't move a circle. A nearby board whose
        tracker moved keeps the stations near it now; it asks for a poll
        only when it keeps some, other than before, and one poll serves
        every board. Without a poll that worked, any change is a reason to
        try again. While the last poll's key was refused (until a poll ends
        otherwise, or reauthentication reloads the entry), nothing asks for
        a poll: Home Assistant stops polling then too.
        """
        data = self.data_or_none
        moved = [
            self._async_keep_stations(board)
            for board in subentries_of_type(self.config_entry, SUBENTRY_TYPE_NEARBY)
        ]
        if self._refused:
            return
        if (
            data is None
            or any(moved)
            or any(
                subentry_circle(self.hass, service)
                != data.on_demand[subentry_id].circle
                for subentry_id, service in self.config_entry.subentries.items()
                if subentry_id in data.on_demand
            )
        ):
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_request_refresh(),
                f"{DOMAIN} poll after a move {self.config_entry.title}",
            )

    @callback
    def _async_keep_stations(self, board: ConfigSubentry) -> bool:
        """Keep the stations near a board's tracker now, if it moved.

        The board's entities are told (see :func:`nearby_signal`). Return
        whether the stations kept now need their departures read (see
        :meth:`NearbyRead.needs_read`): the same ones nearer or farther, in
        any order, need none, nor does keeping none. A
        board added since the last poll has none kept yet: the reload its
        addition starts keeps them.
        """
        if (kept := self.nearby.get(board.subentry_id)) is None:
            return False
        if subentry_circle(self.hass, board) == kept.circle:
            return False
        read = self.nearby[board.subentry_id] = nearby_read(
            self.hass, self.handle, board
        )
        # The board's entities show the new distances, or no position, now.
        async_dispatcher_send(self.hass, nearby_signal(board.subentry_id))
        return read.needs_read(kept.station_ids)

    async def _async_start(self) -> None:
        """Follow what moves circles, poll the first time, then add the entities.

        Following first means a move during the first poll is a refresh
        asked for while it runs, which the poll's end check reads.
        """
        self.update_interval = self._interval
        self._async_follow_circles()
        await self.async_refresh()
        for action in self._when_ready:
            action()
        self._when_ready.clear()

    @property
    def handle(self) -> TransitFeedHandle:
        """Return the open feed."""
        return self.static.data

    @property
    def _refused(self) -> bool:
        """Return whether the last poll's key was refused.

        Home Assistant keeps the last exception after a poll that works, so
        a refusal counts only while the last poll failed.
        """
        return not self.last_update_success and isinstance(
            self.last_exception, ConfigEntryAuthFailed
        )

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        """Ask for no other poll once the key was refused.

        Home Assistant stops polling then; a poll asked for while this one
        ran, or by its end check, would send the refused key again before
        reauthentication.
        """
        super()._async_refresh_finished()
        if self._refused:
            self._requests.async_cancel()

    @override
    async def async_request_refresh(self) -> None:
        """Ask for a refresh; one asked for while a poll runs comes after it.

        Whatever asks (a move, the schedule changing, an entity update):
        the poll running may not have read what it asks for, and the
        debouncer may drop it (see :meth:`_async_read_again_if_stale`).
        """
        if self._poll is not None:
            self._asked_while_polling = True
        await super().async_request_refresh()

    @override
    async def async_shutdown(self) -> None:
        """Stop polling, and end a poll that is running.

        Its reads would fail once the feed closes, which comes next. Only
        the reads' own task is cancelled: the task that asked for the poll,
        such as an entity update someone awaits, sees the poll end without
        data and goes on.
        """
        await super().async_shutdown()
        if (poll := self._poll) is not None:
            poll.cancel()
            await asyncio.wait([poll])

    @override
    async def _async_update_data(self) -> GtfsRealtimeData:
        """Poll the feed, then tell how its realtime fared.

        A realtime source that fails is skipped, showing the schedule. What
        each source refusing requests calls for is decided the same way
        whether or not the poll raised (see :meth:`_async_refusals`).
        """
        # Read in a task of its own, which shutting down can cancel without
        # cancelling the caller.
        poll = self._poll = self.config_entry.async_create_background_task(
            self.hass, self._async_poll(), f"{DOMAIN} read {self.config_entry.title}"
        )
        try:
            data = await poll
        except SourceAuthenticationError as err:
            # The library raises only when credentials the entry gave were
            # refused, which a source's refusal always fails the poll for.
            raise self._async_refusals() or UpdateFailed(
                f"Error reading departures: {failure_text(err)}"
            ) from err
        except MobilityDatabaseError as err:
            raise UpdateFailed(f"Error reading departures: {err}") from err
        finally:
            self._poll = None
        self._async_realtime_fared()
        if (failure := self._async_refusals()) is not None:
            raise failure
        return data

    @callback
    def _async_realtime_fared(self) -> None:
        """Log a realtime layer going down or coming back, once each."""
        title = self.config_entry.title
        for layer, error in self.handle.realtime_errors.items():
            if error is not None and layer not in self._down:
                self._down.add(layer)
                _LOGGER.info(
                    "%s of %s are unavailable, showing the schedule: %s",
                    _LAYER_NAMES[layer],
                    title,
                    error,
                )
            elif error is None and layer in self._down:
                self._down.discard(layer)
                _LOGGER.info("%s of %s are back", _LAYER_NAMES[layer], title)

    @callback
    def _async_refusals(self) -> HomeAssistantError | None:
        """Act on the realtime sources refusing requests; return what fails the poll.

        Each is decided by :func:`source_refusal`. The repair issue is
        raised while any source calls for it, and deleted once none does. A
        refused key fails the poll as refused authentication, which asks
        for a new key, and refused URL credentials fail it as an update; a
        key missing asks for one and lets the poll succeed.
        """
        # Decided per source: a layer's error is only its last failing source's.
        handle = self.handle
        errors = handle.realtime_source_errors
        refused: dict[Refusal, SourceAuthenticationError] = {}
        for feed in handle.rt_feeds:
            if feed.id is not None and isinstance(
                error := errors.get(feed.id), SourceAuthenticationError
            ):
                refused.setdefault(
                    source_refusal(self.config_entry, feed, error), error
                )
        async_set_realtime_auth_issue(
            self.hass,
            self.config_entry,
            Refusal.ISSUE in refused or Refusal.CREDENTIALS_REFUSED in refused,
        )
        if (error := refused.get(Refusal.KEY_REFUSED)) is not None:
            return ConfigEntryAuthFailed(
                f"The realtime feed refused the API key: {error}"
            )
        if (error := refused.get(Refusal.CREDENTIALS_REFUSED)) is not None:
            return UpdateFailed(f"Error reading departures: {failure_text(error)}")
        if Refusal.NO_KEY in refused:
            self.config_entry.async_start_reauth(self.hass)
        return None

    async def _async_poll(self) -> GtfsRealtimeData:
        """Read departures, windows and alerts, and when to poll again.

        The subentries are those the poll starts with: one removed meanwhile
        is still read, and the reload its removal starts polls again. A
        nearby board's stations are those kept when the poll starts, and
        on-demand service's circle is where it is when read; when either
        moves meanwhile, or a refresh is asked for, another poll is asked
        for as this one ends (see :meth:`_async_read_again_if_stale`).
        """
        self._asked_while_polling = False
        self.update_interval = self._interval
        subentries = list(self.config_entry.subentries.values())
        # Kept again each poll, for a schedule that changed; a move while the
        # poll runs keeps them again, from this copy.
        nearby_boards = of_type(subentries, SUBENTRY_TYPE_NEARBY)
        nearby = {
            board.subentry_id: nearby_read(self.hass, self.handle, board)
            for board in nearby_boards
        }
        self.nearby = dict(nearby)
        boards = of_type(subentries, SUBENTRY_TYPE_STOP)
        trips = of_type(subentries, SUBENTRY_TYPE_TRIP)
        departures = await self._async_departures(boards, nearby)
        departures.update(await self._async_trips(trips))
        services = of_type(subentries, SUBENTRY_TYPE_ON_DEMAND)
        on_demand = await self._async_on_demand(services)
        alerts, board_alerts = await self._async_alerts(
            departures, [*boards, *trips, *nearby_boards], nearby
        )
        now = dt_util.utcnow()
        self._poll_again_by(
            [
                *(
                    first
                    for rows in departures.values()
                    if rows and (first := rows[0].effective_departure) is not None
                ),
                *(
                    window.window_start
                    if window.window_start > now
                    else window.window_end
                    for read in on_demand.values()
                    for window in read.windows[:1]
                ),
            ],
            now,
        )
        self._async_read_again_if_stale(nearby_boards, nearby, services, on_demand)
        return GtfsRealtimeData(
            departures=departures,
            board_alerts=board_alerts,
            on_demand=on_demand,
            alerts=alerts,
            nearby_station_ids={
                subentry_id: read.station_ids for subentry_id, read in nearby.items()
            },
        )

    @callback
    def _async_read_again_if_stale(
        self,
        nearby_boards: Sequence[ConfigSubentry],
        nearby: Mapping[str, NearbyRead],
        services: Sequence[ConfigSubentry],
        on_demand: Mapping[str, OnDemandRead],
    ) -> None:
        """Ask for another poll if this one may be stale as it ends.

        The debouncer drops a refresh asked for while a poll runs when its
        cooldown ends before the poll does. So the poll asks again as it
        ends when a refresh was asked for while it ran, or what it read
        moved: a nearby board keeps stations other than those it read (see
        :meth:`NearbyRead.needs_read`), kept again here from where its
        tracker is now, or on-demand service's circle is no longer the one
        it read. The poll holds the lock now, so the debouncer calls a
        refresh once a cooldown from now ends, rate-limited as any
        requested refresh, whether this poll was requested or on the
        interval, and with the entry's polling turned off. A later poll
        that ends stale asks again.
        """
        for board in nearby_boards:
            self._async_keep_stations(board)
        if (
            not self._asked_while_polling
            and not any(
                self.nearby[subentry_id].needs_read(read.station_ids)
                for subentry_id, read in nearby.items()
            )
            and all(
                subentry_circle(self.hass, service)
                == on_demand[service.subentry_id].circle
                for service in services
            )
        ):
            return
        # A call asked for during the poll may come due before the lock is
        # free, and be dropped: the cooldown starts again from now.
        self._requests.async_cancel()
        self._requests.async_schedule_call()

    async def _async_departures(
        self, boards: Sequence[ConfigSubentry], nearby: Mapping[str, NearbyRead]
    ) -> dict[str, Sequence[Departure]]:
        """Read the next departures of each stop board and nearby board.

        In one arrivals read. A nearby board asks at every stop of the
        stations it keeps, unfiltered; one keeping none has no departures
        and asks nothing.
        """
        queries = {
            board.subentry_id: ArrivalsQuery(
                stop_ids=board.data[CONF_STOP_IDS],
                route_ids=board_filter(board.data[CONF_ROUTE_IDS]),
                headsigns=board_filter(board.data[CONF_HEADSIGNS]),
                limit=DEPARTURES,
            )
            for board in boards
        }
        for subentry_id, read in nearby.items():
            if stop_ids := read.stop_ids:
                # No route or headsign filter: None, as an empty one matches
                # nothing.
                queries[subentry_id] = ArrivalsQuery(
                    stop_ids=stop_ids, route_ids=None, headsigns=None, limit=DEPARTURES
                )
        departures: dict[str, Sequence[Departure]] = dict.fromkeys(nearby, ())
        if not queries:
            return departures
        results = await self.handle.get_arrivals(
            list(queries.values()),
            with_vehicles=EntityType.VEHICLE_POSITIONS in self.layers,
            with_alerts=EntityType.SERVICE_ALERTS in self.layers,
        )
        departures.update(zip(queries, results, strict=True))
        return departures

    async def _async_trips(
        self, trips: Sequence[ConfigSubentry]
    ) -> dict[str, Sequence[Departure]]:
        """Read the next departures of each trip, station to station.

        The library asks for each pair of the stations' platforms and merges
        the answers: a boarding reaching several destination platforms is
        one row, its earliest arrival.
        """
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

    async def _async_alerts(
        self,
        departures: dict[str, Sequence[Departure]],
        subentries: Sequence[ConfigSubentry],
        nearby: Mapping[str, NearbyRead],
    ) -> tuple[Sequence[ServiceAlert] | None, dict[str, Sequence[ServiceAlert]]]:
        """Return the feed's alerts, and those that apply to each board and trip.

        A board's or trip's are those the library scopes to it (see
        :meth:`_async_alerts_query`), then those on its departures, each
        once. Alerts are matched as objects: an alert's id is unique only
        within its source. None without a service alerts source, the
        feed's alerts None too.

        The feed's alerts and every board's and trip's scoped ones are read
        in one call, from one fetch of each alerts source, so a failing
        source is asked once for all of them. A board's scoped alerts are
        among the feed's, so with none feed-wide (none published, or every
        source failed) a board keeps only the alerts on its departures. An
        alert naming only a board's stops, station or routes shows even
        with no departure to carry it.
        """
        if EntityType.SERVICE_ALERTS not in self.layers:
            return None, dict.fromkeys(departures, ())
        queries: dict[str, AlertsQuery] = {}
        for subentry in subentries:
            if (query := await self._async_alerts_query(subentry, nearby)) is not None:
                queries[subentry.subentry_id] = query
        alerts, *scoped = await self.handle.get_board_alerts(
            [AlertsQuery(), *queries.values()]
        )
        scoped_alerts = dict(zip(queries, scoped, strict=True))
        board_alerts: dict[str, Sequence[ServiceAlert]] = {}
        for subentry in subentries:
            rows = departures[subentry.subentry_id]
            found: list[ServiceAlert] = []
            for alert in (
                *scoped_alerts.get(subentry.subentry_id, ()),
                *(alert for row in rows for alert in row.alerts),
            ):
                if alert not in found:
                    found.append(alert)
            board_alerts[subentry.subentry_id] = found
        return alerts, board_alerts

    async def _async_alerts_query(
        self, subentry: ConfigSubentry, nearby: Mapping[str, NearbyRead]
    ) -> AlertsQuery | None:
        """Return how the library scopes a board's or trip's alerts; None for none.

        A stop board passes its stops and its routes (None: every route); a
        nearby board every stop of the stations it keeps and every route,
        and gets none while it keeps none; a trip both ends' stops and the
        routes serving both ends, and gets none when no route serves both.
        No filter is ever empty: the library reads one as matching nothing.
        """
        if subentry.subentry_type == SUBENTRY_TYPE_STOP:
            return AlertsQuery(
                stop_ids=subentry.data[CONF_STOP_IDS],
                route_ids=board_filter(subentry.data[CONF_ROUTE_IDS]),
            )
        if subentry.subentry_type == SUBENTRY_TYPE_NEARBY:
            if not (stop_ids := nearby[subentry.subentry_id].stop_ids):
                return None
            return AlertsQuery(stop_ids=stop_ids, route_ids=None)
        origin = subentry.data[CONF_ORIGIN_STOP_IDS]
        destination = subentry.data[CONF_DESTINATION_STOP_IDS]
        if (route_ids := self._trip_routes.get(subentry.subentry_id)) is None:
            handle = self.handle
            schedule = self._schedule_generation
            route_ids = sorted(
                {route.id for route in await handle.get_routes_serving_stops(origin)}
                & {
                    route.id
                    for route in await handle.get_routes_serving_stops(destination)
                }
            )
            # Read from the old schedule if it updated meanwhile: used for
            # this poll only.
            if self._schedule_generation == schedule:
                self._trip_routes[subentry.subentry_id] = route_ids
        if not route_ids:
            return None
        return AlertsQuery(stop_ids=[*origin, *destination], route_ids=route_ids)

    async def _async_on_demand(
        self, services: Sequence[ConfigSubentry]
    ) -> dict[str, OnDemandRead]:
        """Read the next windows of each on-demand service, in its circle now.

        Only windows a rider can be picked up in: the library leaves out the
        others before taking the first ``WINDOWS``, so a drop-off-only
        window sorting first doesn't hide a later pickup.
        """
        reads: dict[str, OnDemandRead] = {}
        for service in services:
            circle = subentry_circle(self.hass, service)
            windows = (
                await self.handle.get_on_demand_windows(
                    circle,
                    limit=WINDOWS,
                    route_ids=board_filter(service.data[CONF_ROUTE_IDS]),
                    pickup=True,
                )
                if circle is not None
                else []
            )
            reads[service.subentry_id] = OnDemandRead(circle=circle, windows=windows)
        return reads

    def _poll_again_by(self, changes: Iterable[datetime], now: datetime) -> None:
        """Poll again just after the first change, if sooner than the interval."""
        if (first := min(changes, default=None)) is None:
            return
        wait = math.ceil((first - now).total_seconds())
        self.update_interval = min(
            self._interval, max(timedelta(seconds=wait), timedelta()) + _PASSED
        )
