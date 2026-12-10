"""Tests for GTFS feeds."""

from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
import dataclasses
from dataclasses import dataclass
from datetime import UTC, datetime
import io
import json
from types import MappingProxyType
from typing import Any
from unittest.mock import PropertyMock, patch
import zipfile

from aiomobilitydatabase.feeds import NearbyStation, TransitFeedHandle, great_circle_m
from google.transit import gtfs_realtime_pb2
from pytest_homeassistant.common import MockConfigEntry, get_fixture_path
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
    mock_stream,
)
from yarl import URL

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryDataWithId,
)
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data import PLATFORMS
from custom_components.mobility_data.catalog import GtfsCandidate
from custom_components.mobility_data.const import (
    CONF_FEED,
    CONF_FEED_TYPE,
    DOMAIN,
    FeedType,
)
from custom_components.mobility_data.gtfs.const import (
    CONF_DESTINATION_NAME,
    CONF_DESTINATION_STOP_IDS,
    CONF_HEADSIGNS,
    CONF_MAX_STATIONS,
    CONF_ORIGIN_NAME,
    CONF_ORIGIN_STOP_IDS,
    CONF_ROUTE_IDS,
    CONF_STATIC_URL,
    CONF_STOP_IDS,
    SUBENTRY_TYPE_NEARBY,
    SUBENTRY_TYPE_ON_DEMAND,
    SUBENTRY_TYPE_STOP,
    SUBENTRY_TYPE_TRIP,
)

# The catalog's hosted copy of mdb-1's latest dataset (feeds_v2.csv).
LATEST_URL = "https://files.mobilitydatabase.org/mdb-1/latest.zip"
# A schedule added by its URL.
STATIC_URL = "https://transit.example.com/gtfs.zip"
# The service alerts of mdb-1 (mdb-2 in feeds_v2.csv), which take an API key
# as the query parameter "key"; also a service alerts URL added by hand.
ALERTS_URL = "https://transit.example.com/alerts.pb"
# Realtime URLs added by hand.
TRIP_UPDATES_URL = "https://transit.example.com/trip-updates.pb"
VEHICLE_POSITIONS_URL = "https://transit.example.com/vehicle-positions.pb"

# The instant the entity tests run at: Monday 2026-12-07, 07:58 in the
# feed's time zone. Main St's next departures are DEV1 at 08:00, LOC1 at
# 08:05 and EXP3 at 08:45; Central Station's (C1, C2) EXP1 at 08:10 and LOC1
# at 08:15 and 08:17; Depot's EXP1 at 08:20, EXP3 at 08:25 and DEV1 at 08:30.
NOW = datetime(2026, 12, 7, 13, 58, tzinfo=UTC)

# Places in the fixture feed (America/Chicago): Main St (stop S1), Central
# Station (platforms C1 and C2, 700 m from Main St), Depot (stop S2, 2.8 km
# away) and the two hospital stops, which only on-demand service serves.
MAIN_ST = (41.0, -87.0)
CENTRAL = (41.005, -87.005)
# Central Station's platforms, 28 m apart.
PLATFORM_1 = (41.0051, -87.0051)
PLATFORM_2 = (41.0049, -87.0049)
DEPOT = (41.02, -87.02)
HOSPITAL = (41.01, -87.035)
# The fixture's stops and a third Central Station platform without a
# position, which no distance can be measured to.
UNLOCATED_PLATFORM_STOPS = (
    get_fixture_path("gtfs/flex/stops.txt", DOMAIN).read_text()
    + "C3,Central Station Platform 3,,,0,CENTRAL\n"
)
# The fixture's stops and 25 more, 160 m apart, north of Main St: N01 to
# N25, 0.1 to 2.5 mi away. More than the 25 a station picker lists.
MANY_STOPS = get_fixture_path("gtfs/flex/stops.txt", DOMAIN).read_text() + "".join(
    f"N{i:02},North {i},{MAIN_ST[0] + i * 160 / 111_195:.6f},{MAIN_ST[1]:.6f},,\n"
    for i in range(1, 26)
)


def gtfs_zip(replace: Mapping[str, str] | None = None) -> bytes:
    """Return the GTFS-Flex fixture feed as a zip, the same bytes every run.

    ``replace`` maps file names to the contents they get instead.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(
            path
            for path in get_fixture_path("gtfs/flex", DOMAIN).iterdir()
            if path.suffix in {".txt", ".geojson"}
        ):
            info = zipfile.ZipInfo(path.name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            content = (replace or {}).get(path.name)
            archive.writestr(
                info, path.read_bytes() if content is None else content.encode()
            )
    return buffer.getvalue()


def _message() -> gtfs_realtime_pb2.FeedMessage:
    """Return an empty GTFS Realtime message."""
    message = gtfs_realtime_pb2.FeedMessage()
    message.header.gtfs_realtime_version = "2.0"
    return message


def trip_updates_message(*delays: tuple[str, str, int]) -> bytes:
    """Return trip updates delaying each (trip, stop) departure by seconds.

    The delay carries on to the trip's later stops.
    """
    message = _message()
    for trip_id, stop_id, delay in delays:
        entity = message.entity.add(id=f"{trip_id}-{stop_id}")
        entity.trip_update.trip.trip_id = trip_id
        update = entity.trip_update.stop_time_update.add(stop_id=stop_id)
        update.departure.delay = delay
    return message.SerializeToString()


def vehicle_positions_message(*vehicles: tuple[str, str, float, float]) -> bytes:
    """Return the positions of (vehicle, trip, latitude, longitude).

    Each has many seats available, and is on its way to its trip's first stop
    (stop_sequence 1).
    """
    message = _message()
    for vehicle_id, trip_id, latitude, longitude in vehicles:
        position = message.entity.add(id=vehicle_id).vehicle
        position.vehicle.id = vehicle_id
        position.trip.trip_id = trip_id
        position.current_stop_sequence = 1
        position.position.latitude = latitude
        position.position.longitude = longitude
        position.occupancy_status = (
            gtfs_realtime_pb2.VehiclePosition.OccupancyStatus.MANY_SEATS_AVAILABLE
        )
        position.current_status = (
            gtfs_realtime_pb2.VehiclePosition.VehicleStopStatus.IN_TRANSIT_TO
        )
    return message.SerializeToString()


@dataclass(frozen=True, kw_only=True)
class Alert:
    """A service alert to serve: what it names, and when it is active.

    ``effect`` is a GTFS Realtime effect name, such as ``DETOUR``.
    """

    id: str
    header: str
    agency_id: str | None = None
    route_id: str | None = None
    direction_id: int | None = None
    stop_id: str | None = None
    trip_id: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    effect: str | None = None


def service_alerts_message(*alerts: Alert) -> bytes:
    """Return a GTFS Realtime message with the alerts."""
    message = _message()
    for alert in alerts:
        entity = message.entity.add(id=alert.id)
        entity.alert.header_text.translation.add(text=alert.header)
        informed = entity.alert.informed_entity.add()
        if alert.agency_id:
            informed.agency_id = alert.agency_id
        if alert.route_id:
            informed.route_id = alert.route_id
        if alert.direction_id is not None:
            informed.direction_id = alert.direction_id
        if alert.stop_id:
            informed.stop_id = alert.stop_id
        if alert.trip_id:
            informed.trip.trip_id = alert.trip_id
        if alert.start or alert.end:
            period = entity.alert.active_period.add()
            if alert.start:
                period.start = int(alert.start.timestamp())
            if alert.end:
                period.end = int(alert.end.timestamp())
        if alert.effect:
            entity.alert.effect = gtfs_realtime_pb2.Alert.Effect.Value(alert.effect)
    return message.SerializeToString()


def alerts_message(*headers: str) -> bytes:
    """Return a GTFS Realtime message with an alert of each header."""
    message = _message()
    for index, header in enumerate(headers):
        entity = message.entity.add(id=f"alert-{index}")
        entity.alert.header_text.translation.add(text=header)
    return message.SerializeToString()


class StreamedResponse(AiohttpClientMockResponse):
    """A mocked download read in chunks, as the library reads a schedule.

    The mocker's own response makes a new stream on every read of
    ``content``, so a chunked read would never end, and it has no
    ``content_length``.
    """

    def __init__(
        self, method: str, url: URL, body: bytes, headers: Mapping[str, str] | None
    ) -> None:
        """Keep one stream of the body."""
        super().__init__(method, url, response=body, headers=headers)
        self._stream = mock_stream(body)

    @property
    def content(self) -> Any:
        """Return the stream of the body."""
        return self._stream

    @property
    def content_length(self) -> int:
        """Return the length of the body."""
        return len(self.response)


def serve_schedule(
    aioclient_mock: AiohttpClientMocker,
    url: str,
    body: bytes | None = None,
    *,
    etag: str | None = None,
) -> None:
    """Serve a schedule zip, the fixture feed unless given, and its HEAD.

    The library asks HEAD for a strong ETag naming the dataset before it
    downloads one.
    """
    data = gtfs_zip() if body is None else body
    headers = {"ETag": etag} if etag else None

    async def respond(method: str, request_url: URL, _: Any) -> StreamedResponse:
        return StreamedResponse(method, request_url, data, headers)

    aioclient_mock.head(url, headers=headers)
    aioclient_mock.get(url, side_effect=respond)


# The feed picker's answer picking mdb-1.
PICK = {CONF_FEED: "mdb-1"}


async def search_catalog(hass: HomeAssistant, **candidate: Any) -> ConfigFlowResult:
    """Search the catalog, finding mdb-1 alone, and return the feed picker.

    The candidate's fields, which the catalog tests check, can be given.
    """
    found = GtfsCandidate(
        **{
            "feed_id": "mdb-1",
            "name": "Example Transit – Buses",
            "large_region": False,
            "needs_api_key": False,
            "api_key_url": None,
            **candidate,
        }
    )
    flow = "custom_components.mobility_data.config_flow"
    with (
        patch(f"{flow}.async_find_gbfs_feeds", return_value=[]),
        patch(f"{flow}.async_find_gtfs_feeds", return_value=[found]),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "search"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_LOCATION: {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0}},
        )
    assert result["step_id"] == "feeds"
    return result


def set_zone(
    hass: HomeAssistant, entity_id: str, place: tuple[float, float], radius: float
) -> None:
    """Set a zone's state at a place, with a radius in meters."""
    hass.states.async_set(
        entity_id,
        "0",
        {
            EntityStateAttribute.LATITUDE: place[0],
            EntityStateAttribute.LONGITUDE: place[1],
            ZoneEntityStateAttribute.RADIUS: radius,
        },
    )


async def add_subentry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subentry_type: str,
    data: dict[str, Any],
    *,
    subentry_id: str,
    title: str,
    unique_id: str,
) -> None:
    """Add a subentry to a loaded entry and wait for the entry to reload."""
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(data),
            subentry_id=subentry_id,
            subentry_type=subentry_type,
            title=title,
            unique_id=unique_id,
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def stop_board(
    subentry_id: str,
    name: str,
    stop_ids: list[str],
    route_ids: list[str] | None = None,
    headsigns: list[str] | None = None,
) -> ConfigSubentryDataWithId:
    """Return a stop board's subentry, as the stop flow adds it."""
    routes = route_ids or []
    signs = headsigns or []
    return ConfigSubentryDataWithId(
        data={
            CONF_STOP_IDS: stop_ids,
            CONF_NAME: name,
            CONF_ROUTE_IDS: routes,
            CONF_HEADSIGNS: signs,
        },
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_STOP,
        title=name,
        unique_id=json.dumps(
            [sorted(stop_ids), sorted(routes), sorted(signs)], separators=(",", ":")
        ),
    )


def trip(
    subentry_id: str,
    origin: tuple[str, list[str]],
    destination: tuple[str, list[str]],
) -> ConfigSubentryDataWithId:
    """Return a trip's subentry from (name, stop ids) of each end."""
    return ConfigSubentryDataWithId(
        data={
            CONF_ORIGIN_STOP_IDS: origin[1],
            CONF_ORIGIN_NAME: origin[0],
            CONF_DESTINATION_STOP_IDS: destination[1],
            CONF_DESTINATION_NAME: destination[0],
        },
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_TRIP,
        title=f"{origin[0]} → {destination[0]}",
        unique_id=json.dumps(
            [sorted(origin[1]), sorted(destination[1])], separators=(",", ":")
        ),
    )


def on_demand(
    subentry_id: str, title: str, circle: dict[str, Any], unique_id: str
) -> ConfigSubentryDataWithId:
    """Return an on-demand subentry of every route, in circle data."""
    return ConfigSubentryDataWithId(
        data={**circle, CONF_ROUTE_IDS: []},
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_ON_DEMAND,
        title=title,
        unique_id=json.dumps([unique_id, []], separators=(",", ":")),
    )


def nearby_board(
    subentry_id: str, entity_id: str, radius: float, max_stations: int
) -> ConfigSubentryDataWithId:
    """Return a nearby board's subentry, as the nearby flow adds it.

    Its title names the tracker by its object id, as a state without a
    friendly name does.
    """
    name = entity_id.split(".", 1)[1]
    return ConfigSubentryDataWithId(
        data={
            CONF_ENTITY_ID: entity_id,
            CONF_RADIUS: radius,
            CONF_MAX_STATIONS: max_stations,
        },
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_NEARBY,
        title=f"{name} nearby ({round(radius)} m)",
        unique_id=f"{entity_id},{round(radius)},{max_stations}",
    )


def url_feed(
    *subentries: ConfigSubentryDataWithId, **realtime_urls: str
) -> MockConfigEntry:
    """Return the fixture feed added by URL, with realtime URLs and subentries."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Flex Transit",
        unique_id=STATIC_URL,
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_STATIC_URL: STATIC_URL,
            **realtime_urls,
        },
        subentries_data=subentries,
    )


async def setup_feed(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up a feed entry and wait until its feed opened and was first polled."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@contextmanager
def only_platform(platform: Platform) -> Generator[None]:
    """Set up GTFS feeds with one platform, as a platform's snapshot needs."""
    with patch.dict(PLATFORMS, {FeedType.GTFS: [platform]}):
        yield


@contextmanager
def refreshed(
    entry: ConfigEntry,
    *,
    removed: Iterable[str] = (),
    regrouped: Mapping[str, tuple[str, ...]] | None = None,
    unlocated: Iterable[str] = (),
) -> Iterator[None]:
    """Refresh the entry's feed, as far as station pickers read it.

    The ``removed`` stations go, with their stops; a ``regrouped`` station
    gets the stops given. Every stop stays in one station, and a stop no
    station has any more goes. The ``unlocated`` stops lose their
    coordinates, and stay in their station: the library groups stops by
    parent station only. Nearest stations are measured from the result as
    the library measures them: each station with its stops with a
    position, its nearest one, and that one's distance.
    """
    handle = entry.runtime_data.static.data_or_none
    stations = {
        station_id: station
        for station_id, station in handle.stations_by_id.items()
        if station_id not in removed
    }
    for station_id, stop_ids in (regrouped or {}).items():
        assert stop_ids, "the library never makes an empty station"
        stations[station_id] = dataclasses.replace(
            stations[station_id], stop_ids=stop_ids
        )
    kept = [stop_id for station in stations.values() for stop_id in station.stop_ids]
    assert len(kept) == len(set(kept)), "a stop in two stations"
    grouped = {
        stop_id
        for station in handle.stations_by_id.values()
        for stop_id in station.stop_ids
    }
    stops = {
        stop_id: stop
        for stop_id, stop in handle.stops_by_id.items()
        if stop_id not in grouped - set(kept)
    }
    for stop_id in unlocated:
        assert stop_id in kept, "only a stop a station still has loses its position"
        stops[stop_id] = dataclasses.replace(
            stops[stop_id], latitude=None, longitude=None
        )

    def stations_nearest(
        _handle: TransitFeedHandle,
        latitude: float,
        longitude: float,
        *,
        limit: int | None = None,
    ) -> list[NearbyStation]:
        near = []
        for station in stations.values():
            located = [
                stops[stop_id]
                for stop_id in station.stop_ids
                if stops[stop_id].latitude is not None
                and stops[stop_id].longitude is not None
            ]
            if not located:
                continue
            distances = {
                stop.id: great_circle_m(
                    latitude, longitude, stop.latitude, stop.longitude
                )
                for stop in located
            }
            nearest = min(distances, key=lambda stop_id: (distances[stop_id], stop_id))
            near.append(
                NearbyStation(
                    dataclasses.replace(
                        station, stop_ids=tuple(stop.id for stop in located)
                    ),
                    nearest,
                    distances[nearest],
                )
            )
        near.sort(key=lambda item: (item.distance_m, item.station.id))
        return near[:limit]

    with (
        patch.object(
            TransitFeedHandle,
            "stations_by_id",
            new_callable=PropertyMock,
            return_value=stations,
        ),
        patch.object(
            TransitFeedHandle,
            "stops_by_id",
            new_callable=PropertyMock,
            return_value=stops,
        ),
        patch.object(
            TransitFeedHandle,
            "stations_nearest",
            autospec=True,
            side_effect=stations_nearest,
        ),
    ):
        yield
