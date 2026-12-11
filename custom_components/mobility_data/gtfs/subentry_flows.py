"""Subentry flows of a GTFS feed: stop boards, trips, on-demand service, nearby boards."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set as AbstractSet
from contextlib import contextmanager
import json
from typing import Any

from aiomobilitydatabase.feeds import (
    FeedClosedError,
    NearbyStation,
    OnDemandService,
    StationGroup,
    TransitFeedHandle,
)
import probatio

from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN, ENTITY_ID_HOME
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_ZONE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from custom_components.mobility_data.circles import (
    TRACKER_SCHEMA,
    CircleRejected,
    CircleSubentryFlow,
    circle_moves,
    data_circle,
    on_demand_unique_id,
    tracker_position,
)
from custom_components.mobility_data.labels import (
    SEPARATOR,
    bearing,
    distance_and_direction,
    with_distance,
)

from .const import (
    CONF_DESTINATION_NAME,
    CONF_DESTINATION_STOP_IDS,
    CONF_HEADSIGNS,
    CONF_MAX_STATIONS,
    CONF_ORIGIN_NAME,
    CONF_ORIGIN_STOP_IDS,
    CONF_ROUTE_IDS,
    CONF_STATION_ID,
    CONF_STOP_IDS,
    DEFAULT_MAX_STATIONS,
    DEFAULT_NEARBY_RADIUS,
    DEFAULT_RADIUS,
    MAX_STATIONS,
    NEAREST_STATIONS,
)
from .coordinator import GtfsConfigEntry

# The starting points of the stop and trip pickers: a zone, or a spot on the
# map (no radius: the nearest stations are listed wherever they are).
ZONE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ZONE): EntitySelector(
            EntitySelectorConfig(domain=ZONE_DOMAIN)
        )
    }
)
POINT_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_LOCATION): LocationSelector(LocationSelectorConfig())}
)
# How many stations their descriptions say are listed.
COUNT_PLACEHOLDER = {"count": str(NEAREST_STATIONS)}


def unique_id_of(*parts: Iterable[str]) -> str:
    """Identify a subentry by sorted lists of ids, unambiguously."""
    return json.dumps([sorted(part) for part in parts], separators=(",", ":"))


def headsign_choices(
    shown: AbstractSet[str],
    anywhere: AbstractSet[str],
    serving: AbstractSet[str],
    route_ids: Sequence[str],
    stored: Sequence[str],
) -> tuple[set[str], list[str]]:
    """Return the headsigns a board offers, and those of them it picks.

    ``shown``: the headsigns the picked routes show at the station now
    (every route's, with none picked); ``anywhere``: those every route
    shows there now; ``serving``: the routes serving the station now;
    ``route_ids``: the routes picked; ``stored``: the headsigns the board
    has (none for a new one).

    Offered: ``shown``, and every stored one. Picked: the stored ones, but
    for those known to match nothing on the picked routes: shown at the
    station now only by unpicked routes, while every picked route serves
    it (so what they show is known). While a picked route doesn't serve
    the station now, none is dropped: it may show them when it's back.
    """
    known = all(route_id in serving for route_id in route_ids)
    return set(shown) | set(stored), [
        headsign
        for headsign in stored
        if not (known and headsign in anywhere and headsign not in shown)
    ]


def require_stations_in(
    hass: HomeAssistant, handle: TransitFeedHandle, data: dict[str, Any]
) -> None:
    """Reject a circle without a station: one of its boarding stops inside."""
    if (circle := data_circle(hass, data)) is None or not handle.stations_in(circle):
        raise CircleRejected("no_stops_in_zone")


def station_options(
    hass: HomeAssistant,
    handle: TransitFeedHandle,
    latitude: float,
    longitude: float,
    near: Sequence[NearbyStation],
) -> list[SelectOptionDict]:
    """Label stations listed nearest a point, as the GBFS station picker does.

    Each has its distance and compass direction from the point to its
    nearest boarding stop; a name more than one of them has gets the
    station's id too.
    """
    stops = handle.stops_by_id
    names = Counter(item.station.name for item in near)
    options: list[SelectOptionDict] = []
    for item in near:
        stop = stops[item.stop_id]
        # The nearest of the station's stops with a position, so it has one.
        assert stop.latitude is not None and stop.longitude is not None
        name = item.station.name
        title = name if names[name] == 1 else f"{name}{SEPARATOR}{item.station.id}"
        degrees = bearing(latitude, longitude, stop.latitude, stop.longitude)
        label = with_distance(
            title,
            *distance_and_direction(hass.config.units, item.distance_m, degrees),
        )
        options.append(SelectOptionDict(value=item.station.id, label=label))
    return options


def station_schema(options: list[SelectOptionDict]) -> probatio.Schema:
    """Ask for one of the stations listed, in their order."""
    return probatio.Schema(
        {
            probatio.Required(CONF_STATION_ID): SelectSelector(
                SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
            )
        }
    )


def choices_schema(key: str, options: Sequence[SelectOptionDict]) -> probatio.Schema:
    """Ask for any number of the options; none means all of them."""
    return probatio.Schema(
        {
            probatio.Optional(key): SelectSelector(
                SelectSelectorConfig(
                    options=list(options),
                    multiple=True,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


def labelled_options(labels: Mapping[str, str]) -> list[SelectOptionDict]:
    """Offer each id once, by its label, in the labels' order."""
    return [
        SelectOptionDict(value=value, label=label)
        for value, label in sorted(
            labels.items(), key=lambda item: (item[1].casefold(), item[0])
        )
    ]


def stored_route_labels(
    handle: TransitFeedHandle, route_ids: Iterable[str]
) -> dict[str, str]:
    """Label stored routes by display name; by id when gone from the feed.

    A reconfigure offers them beside those serving now, so a filter is
    never widened by dropping a route the schedule no longer runs there.
    """
    routes = handle.routes_by_id
    return {
        route_id: route.display_name
        if (route := routes.get(route_id)) is not None
        else route_id
        for route_id in route_ids
    }


def service_route_labels(services: Iterable[OnDemandService]) -> dict[str, str]:
    """Label the routes of on-demand services by name; by id without a record."""
    return {
        service.route_id: service.route.display_name
        if service.route is not None
        else service.route_id
        for service in services
    }


class GtfsFlow(ConfigSubentryFlow):
    """Steps of a GTFS subentry, reading the entry's open feed."""

    def _feed(self) -> TransitFeedHandle:
        """Return the entry's open feed, or abort while there is none.

        The schedule opens in the background after setup, and can take
        minutes the first time.
        """
        entry: GtfsConfigEntry = self._get_entry()
        if (
            entry.state is not ConfigEntryState.LOADED
            or (handle := entry.runtime_data.static.data_or_none) is None
        ):
            raise AbortFlow("not_ready")
        return handle

    @contextmanager
    def _reading(self) -> Iterator[TransitFeedHandle]:
        """Read the entry's open feed, or abort while there is none.

        Reloading the entry closes the feed, and a read it closes under
        raises ``FeedClosedError``: the flow aborts as it would before the
        feed opened.
        """
        handle = self._feed()
        try:
            yield handle
        except FeedClosedError as err:
            raise AbortFlow("not_ready") from err


class GtfsCircleFlow(CircleSubentryFlow, GtfsFlow):
    """Steps of a GTFS subentry that covers a circle: the circle first."""

    default_radius = DEFAULT_RADIUS


class GtfsStationFlow(GtfsFlow):
    """Steps picking a station from those nearest a zone or a spot on the map.

    A handler calls ``_async_step_near_zone`` and ``_async_step_near_location``
    with its own step ids. Each lists the stations nearest the point picked
    and continues in :meth:`async_stations_listed`, with their options in
    ``_options``; the handler reads the one picked with
    :meth:`_picked_station`, or from ``stations_by_id`` itself.
    Every listing aborts without the stations it needs: fewer stations with
    a position than :meth:`_stations_needed`, or none besides the one not
    to list. A handler calls ``_require_stations`` before asking where to
    list them from, so it aborts before anything is picked; a refresh can
    still take them while it is open, and the next listing aborts then.
    """

    def __init__(self) -> None:
        """Initialize the flow."""
        self._options: list[SelectOptionDict] = []
        # The point the stations were last listed from.
        self._point: tuple[float, float] | None = None

    def _excluded_station(self) -> str | None:
        """Return the id of the station not to list. None by default."""
        return None

    def _stations_needed(self) -> int:
        """Return how many stations with a position a listing needs. 1 by default."""
        return 1

    async def async_stations_listed(self) -> SubentryFlowResult:
        """Continue with the stations listed."""
        raise NotImplementedError

    def _require_stations(self) -> None:
        """Abort without the stations a listing needs, before asking where from.

        The listing itself, from home. Without a radius, how many stations
        are found, and whether one besides the station not to list is among
        them, is the same from any point; home is just where to search from.
        """
        self._nearest(
            self._feed(), self.hass.config.latitude, self.hass.config.longitude
        )

    def _nearest(
        self, handle: TransitFeedHandle, latitude: float, longitude: float
    ) -> list[NearbyStation]:
        """Return the stations to list nearest a point, or abort without them.

        At most NEAREST_STATIONS, nearest first, however far. The station
        not to list is left out, and the next one listed in its place.

        The feed can lose stations while the flow is open, when it
        refreshes. One query decides: fewer stations with a position than
        the listing needs aborts, as none or only one; with enough, but
        none besides the one not to list, that one is the only one left.
        """
        excluded = self._excluded_station()
        # At least 2: enough to tell one station with a position from two.
        limit = NEAREST_STATIONS if excluded is None else NEAREST_STATIONS + 1
        found = handle.stations_nearest(latitude, longitude, limit=limit)
        if len(found) < self._stations_needed():
            raise AbortFlow("one_station" if found else "no_stations")
        if near := [item for item in found if item.station.id != excluded]:
            return near[:NEAREST_STATIONS]
        raise AbortFlow("same_station")

    def _picked_station(self, station_id: str) -> StationGroup | None:
        """Return the station picked as the feed has it now, or None when gone.

        The feed can refresh after the stations are listed: the station's
        platforms are read again, and without the station the stations are
        listed again from the same point.
        """
        handle = self._feed()
        if (station := handle.stations_by_id.get(station_id)) is None:
            self._list_again(handle)
        return station

    def _list_again(self, handle: TransitFeedHandle) -> None:
        """List the stations again from the point they were last listed from."""
        assert self._point is not None
        self._list_stations(handle, *self._point)

    async def _async_step_near_zone(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Pick a zone, Home to start with, to list the stations nearest it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            # The selector checks the id's form, not that the zone exists.
            if self.hass.states.get(zone_id) is None:
                errors[CONF_ZONE] = "zone_not_found"
            elif (position := tracker_position(self.hass, zone_id)) is None:
                errors[CONF_ZONE] = "zone_unplaceable"
            else:
                self._list_stations(self._feed(), *position)
                return await self.async_stations_listed()
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                ZONE_SCHEMA, user_input or {CONF_ZONE: ENTITY_ID_HOME}
            ),
            errors=errors,
            description_placeholders=COUNT_PLACEHOLDER,
        )

    async def _async_step_near_location(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Pick a spot on the map, home to start with, to list the stations nearest it."""
        if user_input is not None:
            location = user_input[CONF_LOCATION]
            self._list_stations(
                self._feed(), location[CONF_LATITUDE], location[CONF_LONGITUDE]
            )
            return await self.async_stations_listed()
        home = {
            CONF_LOCATION: {
                CONF_LATITUDE: self.hass.config.latitude,
                CONF_LONGITUDE: self.hass.config.longitude,
            }
        }
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(POINT_SCHEMA, home),
            description_placeholders=COUNT_PLACEHOLDER,
        )

    def _list_stations(
        self, handle: TransitFeedHandle, latitude: float, longitude: float
    ) -> None:
        """List the stations nearest a point, or abort without any."""
        near = self._nearest(handle, latitude, longitude)
        self._point = (latitude, longitude)
        self._options = station_options(self.hass, handle, latitude, longitude, near)


class StopSubentryFlowHandler(GtfsStationFlow):
    """Handle adding a stop board: a station's departures, optionally narrowed."""

    def __init__(self) -> None:
        """Initialize the flow."""
        super().__init__()
        self._stop_ids: list[str] = []
        self._name = ""
        self._route_ids: list[str] = []
        self._headsigns: list[str] = []
        # The routes serving the station, as the routes step read them.
        self._serving: frozenset[str] = frozenset()
        # Whether the routes step showed its form.
        self._routes_shown = False

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask where to list the nearest stations from."""
        self._require_stations()
        return self.async_show_menu(step_id="user", menu_options=["zone", "location"])

    async def async_step_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the zone to list the nearest stations from."""
        return await self._async_step_near_zone("zone", user_input)

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the spot on the map to list the nearest stations from."""
        return await self._async_step_near_location("location", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Narrow the board to other routes and headsigns."""
        self._feed()
        data = self._get_reconfigure_subentry().data
        self._stop_ids = list(data[CONF_STOP_IDS])
        self._name = data[CONF_NAME]
        self._route_ids = list(data[CONF_ROUTE_IDS])
        self._headsigns = list(data[CONF_HEADSIGNS])
        return await self.async_step_routes()

    async def async_stations_listed(self) -> SubentryFlowResult:
        """Go on to pick one of the stations."""
        return await self.async_step_stop()

    async def async_step_stop(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a station: the board gets every platform it has."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (station := self._picked_station(user_input[CONF_STATION_ID])) is None:
                errors["base"] = "station_gone"
            else:
                self._stop_ids = list(station.stop_ids)
                self._name = station.name
                return await self.async_step_routes()
        return self.async_show_form(
            step_id="stop", data_schema=station_schema(self._options), errors=errors
        )

    async def async_step_routes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Optionally narrow the board to routes serving the station.

        A board being reconfigured is offered its stored routes too, picked
        as stored, so one the station no longer has stays in its filter
        unless unpicked.
        """
        if user_input is not None:
            self._route_ids = user_input.get(CONF_ROUTE_IDS, [])
            return await self.async_step_headsigns()
        with self._reading() as handle:
            routes = await handle.get_routes_serving_stops(self._stop_ids)
            self._serving = frozenset(route.id for route in routes)
            options = labelled_options(
                {
                    **stored_route_labels(handle, self._route_ids),
                    **{route.id: route.display_name for route in routes},
                }
            )
        if not options:
            # Nothing to narrow (none stored either): every route. A board
            # being reconfigured is still offered its stored headsigns.
            self._route_ids = []
            return await self.async_step_headsigns()
        self._routes_shown = True
        return self.async_show_form(
            step_id="routes",
            data_schema=self.add_suggested_values_to_schema(
                choices_schema(CONF_ROUTE_IDS, options),
                {CONF_ROUTE_IDS: self._route_ids},
            ),
        )

    async def async_step_headsigns(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Optionally narrow the board to headsigns shown at the station.

        Offered and picked as :func:`headsign_choices` says. With none to
        offer, the form is skipped and the board shows every headsign: the
        offer holds every stored one, so a reconfigure has none to keep. A
        reconfigure that showed no routes either aborts instead, rather
        than end without showing anything.
        """
        if user_input is not None:
            return self._async_finish(user_input.get(CONF_HEADSIGNS, []))
        serving = self._serving
        with self._reading() as handle:
            # One read each for all the station's platforms.
            anywhere = set(await handle.get_headsigns_serving_stops(self._stop_ids))
            # Only the picked routes serving the station show any there: none
            # serving it is an empty filter, which shows none.
            shown = (
                set(
                    await handle.get_headsigns_serving_stops(
                        self._stop_ids,
                        route_ids=[
                            route_id
                            for route_id in self._route_ids
                            if route_id in serving
                        ],
                    )
                )
                if self._route_ids
                else anywhere
            )
        offered, picked = headsign_choices(
            shown, anywhere, serving, self._route_ids, self._headsigns
        )
        if not offered:
            if self.source == SOURCE_RECONFIGURE and not self._routes_shown:
                return self.async_abort(reason="nothing_to_change")
            return self._async_finish([])
        return self.async_show_form(
            step_id="headsigns",
            data_schema=self.add_suggested_values_to_schema(
                choices_schema(
                    CONF_HEADSIGNS,
                    labelled_options({headsign: headsign for headsign in offered}),
                ),
                {CONF_HEADSIGNS: picked},
            ),
        )

    def _async_finish(self, headsigns: list[str]) -> SubentryFlowResult:
        """Add the board, or update the one being reconfigured."""
        data = {
            CONF_STOP_IDS: self._stop_ids,
            CONF_NAME: self._name,
            CONF_ROUTE_IDS: self._route_ids,
            CONF_HEADSIGNS: headsigns,
        }
        unique_id = unique_id_of(self._stop_ids, self._route_ids, headsigns)
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                data=data,
                unique_id=unique_id,
            )
        return self.async_create_entry(title=self._name, data=data, unique_id=unique_id)


class TripSubentryFlowHandler(GtfsStationFlow):
    """Handle adding a trip: departures from one station toward another.

    No station's stops are kept between steps: only the origin's id, the
    point its stations were listed from, and what any picker keeps (the
    options listed and the point they were listed from). Both ends are
    read from one ``stations_by_id`` when the destination is picked, so a
    refresh in between can't store a station that is gone, or ends sharing
    a platform.
    """

    def __init__(self) -> None:
        """Initialize the flow."""
        super().__init__()
        self._origin_id: str | None = None
        self._origin_point: tuple[float, float] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask where to list the stations nearest the origin from."""
        self._require_stations()
        return self.async_show_menu(
            step_id="user", menu_options=["origin_zone", "origin_location"]
        )

    async def async_step_origin_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the zone to list the origin's nearest stations from."""
        return await self._async_step_near_zone("origin_zone", user_input)

    async def async_step_origin_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the spot on the map to list the origin's nearest stations from."""
        return await self._async_step_near_location("origin_location", user_input)

    async def async_step_destination(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask where to list the stations nearest the destination from.

        Aborts when a refresh left no station with a position besides the
        origin.
        """
        self._require_stations()
        return self.async_show_menu(
            step_id="destination",
            menu_options=["destination_zone", "destination_location"],
        )

    async def async_step_destination_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the zone to list the destination's nearest stations from."""
        return await self._async_step_near_zone("destination_zone", user_input)

    async def async_step_destination_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the spot on the map to list the destination's nearest stations from."""
        return await self._async_step_near_location("destination_location", user_input)

    def _excluded_station(self) -> str | None:
        """Leave out the origin when listing destinations: a trip goes elsewhere."""
        return self._origin_id

    def _stations_needed(self) -> int:
        """Need two stations to list origins: one for each end of the trip.

        Listing destinations, the origin is picked: with no other station
        left, the listing aborts as having only the origin.
        """
        return 2 if self._origin_id is None else 1

    async def async_stations_listed(self) -> SubentryFlowResult:
        """Go on to pick the station of the end being picked."""
        if self._origin_id is None:
            return await self.async_step_origin_station()
        return await self.async_step_destination_station()

    async def async_step_origin_station(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the station the trip starts at."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (station := self._picked_station(user_input[CONF_STATION_ID])) is None:
                errors["base"] = "station_gone"
            else:
                self._origin_id = station.id
                self._origin_point = self._point
                return await self.async_step_destination()
        return self._async_show_origins(errors)

    def _async_show_origins(self, errors: dict[str, str]) -> SubentryFlowResult:
        """Show the origins listed."""
        return self.async_show_form(
            step_id="origin_station",
            data_schema=station_schema(self._options),
            errors=errors,
        )

    async def async_step_destination_station(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the station the trip goes to, and add the trip.

        Both ends are read now, from one ``stations_by_id``. With the origin
        gone, the origins are listed again from where they were, so the
        trip can still be added from another origin nearby; it is aborted
        only if fewer than two stations with a position are left. A
        destination gone lists the destinations again.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            handle = self._feed()
            stations = handle.stations_by_id
            assert self._origin_id is not None
            if (origin := stations.get(self._origin_id)) is None:
                # Origins again: none is left out, not even this one, should
                # a later refresh bring it back, and two stations are needed.
                self._origin_id = None
                self._point = self._origin_point
                self._list_again(handle)
                return self._async_show_origins({"base": "origin_gone"})
            # One mapping groups each stop in one station, and the origin
            # isn't listed: the two ends share no platform.
            if (destination := stations.get(user_input[CONF_STATION_ID])) is None:
                errors["base"] = "station_gone"
            else:
                return self.async_create_entry(
                    title=f"{origin.name} → {destination.name}",
                    data={
                        CONF_ORIGIN_STOP_IDS: list(origin.stop_ids),
                        CONF_ORIGIN_NAME: origin.name,
                        CONF_DESTINATION_STOP_IDS: list(destination.stop_ids),
                        CONF_DESTINATION_NAME: destination.name,
                    },
                    unique_id=unique_id_of(origin.stop_ids, destination.stop_ids),
                )
            self._list_again(handle)
        return self.async_show_form(
            step_id="destination_station",
            data_schema=station_schema(self._options),
            errors=errors,
        )


class OnDemandSubentryFlowHandler(GtfsCircleFlow):
    """Handle adding on-demand (GTFS-Flex) service in a circle."""

    def __init__(self) -> None:
        """Initialize the flow."""
        self._title = ""
        self._circle: dict[str, Any] = {}
        self._routes: list[SelectOptionDict] = []
        self._route_ids: list[str] = []

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask how to place the circle."""
        self._feed()
        return self.async_show_menu(
            step_id="user", menu_options=["tracker", "location"]
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Narrow the service to other routes: those picking up where the circle is now, or kept.

        The routes stored stay offered, so a tracker or zone away from
        service, gone or without a position keeps them; with neither,
        there's nothing to pick.
        """
        data = self._get_reconfigure_subentry().data
        self._circle = {
            key: value for key, value in data.items() if key != CONF_ROUTE_IDS
        }
        self._route_ids = list(data[CONF_ROUTE_IDS])
        with self._reading() as handle:
            circle = data_circle(self.hass, self._circle)
            services = (
                await handle.get_on_demand_services(circle, pickup=True)
                if circle is not None
                else ()
            )
            stored = stored_route_labels(handle, self._route_ids)
        if circle is None and not stored:
            return self.async_abort(reason="circle_unavailable")
        self._routes = labelled_options({**stored, **service_route_labels(services)})
        if not self._routes:
            return self.async_abort(reason="no_on_demand_in_zone")
        return await self.async_step_routes()

    async def async_circle_placed(
        self, title: str, data: dict[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """List the routes of the on-demand service in the circle.

        A person or device tracker is taken without them, away from service
        or without a position: it moves, and service may be where it goes.
        A zone or map circle stays put (see :func:`circle_moves`): one
        with no service in the schedule picking up in it is asked for again.
        """
        self._title = title
        self._circle = data
        self._routes = await self._async_route_options()
        if self._routes:
            return await self.async_step_routes()
        if circle_moves(data):
            return self._async_finish([])
        raise CircleRejected("no_on_demand_in_zone")

    async def _async_route_options(self) -> list[SelectOptionDict]:
        """Return the routes of the on-demand service picking up in the circle.

        The circle is placed where it is now; the whole schedule counts, not
        only service running now. Service that only drops off there is no
        service there, as the windows shown count only those picking up.
        """
        with self._reading() as handle:
            if (circle := data_circle(self.hass, self._circle)) is None:
                return []
            services = await handle.get_on_demand_services(circle, pickup=True)
        return labelled_options(service_route_labels(services))

    async def async_step_routes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Optionally narrow the service to some of its routes."""
        if user_input is not None:
            return self._async_finish(user_input.get(CONF_ROUTE_IDS, []))
        # A reconfigure offers every stored route; adding stores none yet.
        return self.async_show_form(
            step_id="routes",
            data_schema=self.add_suggested_values_to_schema(
                choices_schema(CONF_ROUTE_IDS, self._routes),
                {CONF_ROUTE_IDS: self._route_ids},
            ),
        )

    def _async_finish(self, route_ids: list[str]) -> SubentryFlowResult:
        """Add the service, or update the one being reconfigured."""
        data = {**self._circle, CONF_ROUTE_IDS: route_ids}
        unique_id = on_demand_unique_id(self._circle, route_ids)
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                data=data,
                unique_id=unique_id,
            )
        return self.async_create_entry(
            title=self._title, data=data, unique_id=unique_id
        )


class NearbySubentryFlowHandler(GtfsCircleFlow):
    """Handle adding a nearby board: departures at the stations near a tracker.

    One step: the person, device tracker or zone, a radius and how many of
    the nearest stations to keep. The stations are found wherever it is
    whenever it moves (a zone when it's moved), so none are picked or
    stored here.
    """

    default_radius = DEFAULT_NEARBY_RADIUS
    tracker_schema = TRACKER_SCHEMA.extend(
        {
            probatio.Required(CONF_MAX_STATIONS): NumberSelector(
                NumberSelectorConfig(
                    min=1, max=MAX_STATIONS, step=1, mode=NumberSelectorMode.BOX
                )
            )
        }
    )
    tracker_title = "{name} nearby ({radius} m)"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the person, device tracker or zone, once the feed is open."""
        self._feed()
        return await self.async_step_tracker()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Follow another tracker or zone, or change the radius or station cap."""
        return await self.async_step_change_tracker()

    def _new_tracker(self) -> dict[str, Any]:
        """Return what a new board starts with: 500 m and 5 stations."""
        return {**super()._new_tracker(), CONF_MAX_STATIONS: DEFAULT_MAX_STATIONS}

    def _tracker_errors(self, user_input: Mapping[str, Any]) -> dict[str, str]:
        """Refuse a cap that isn't a whole number.

        The number selector checks only the cap's range, which a fraction
        or NaN passes.
        """
        if not float(user_input[CONF_MAX_STATIONS]).is_integer():
            return {CONF_MAX_STATIONS: "invalid_station_cap"}
        return {}

    async def async_circle_placed(
        self, title: str, data: dict[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """Add the board, or update the one being reconfigured.

        Its cap is a whole number (see :meth:`_tracker_errors`). Its unique
        ID is the tracker's or zone's and the rounded radius's, plus the
        cap; moving onto another board's aborts as already_configured. A
        zone stays put (see :func:`circle_moves`), and stations don't move:
        one without a station within the radius is asked for again, as the
        board would show nothing. A person or device tracker is taken
        anywhere: it moves.
        """
        if not circle_moves(data):
            require_stations_in(self.hass, self._feed(), data)
        cap = int(data[CONF_MAX_STATIONS])
        data = {**data, CONF_MAX_STATIONS: cap}
        unique_id = f"{unique_id},{cap}"
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=title,
                data=data,
                unique_id=unique_id,
            )
        return self.async_create_entry(title=title, data=data, unique_id=unique_id)
