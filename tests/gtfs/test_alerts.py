"""Tests for service alerts: the feed's, each board's, and each departure's."""

from collections.abc import Sequence
from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from aiomobilitydatabase.feeds import AlertsQuery, ServiceAlert, TransitFeedHandle
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    get_fixture_path,
    load_fixture,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import CONF_ENTITY_ID, CONF_RADIUS
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_FEED_ID,
    CONF_SERVICE_ALERTS_URL,
    CONF_TRIP_UPDATES_URL,
)
from tests import CATALOG_URL

from . import (
    ALERTS_URL,
    MAIN_ST,
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    Alert,
    gtfs_zip,
    on_demand,
    serve_schedule,
    service_alerts_message,
    set_zone,
    setup_feed,
    stop_board,
    trip,
    trip_updates_message,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

REALTIME = {
    CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL,
    CONF_SERVICE_ALERTS_URL: ALERTS_URL,
}
ALERTS = (
    Alert(id="main-st", header="Main St stop closed", stop_id="S1"),
    Alert(id="detour", header="Express detour", route_id="EXP", effect="DETOUR"),
    # Central Station, the parent of platforms C1 and C2.
    Alert(id="elevator", header="Central Station elevator out", stop_id="CENTRAL"),
    Alert(
        id="ended",
        header="Main St was flooded",
        stop_id="S1",
        start=NOW - timedelta(hours=1),
        end=NOW - timedelta(minutes=30),
    ),
    Alert(id="loc1", header="LOC1 delayed", trip_id="LOC1"),
    Alert(
        id="strike",
        header="Strike this afternoon",
        agency_id="A",
        start=NOW + timedelta(minutes=62),
        end=NOW + timedelta(minutes=122),
    ),
)
BOARDS = (
    stop_board("main_st", "Main St", ["S1"]),
    stop_board("central", "Central Station", ["C1", "C2"], route_ids=["EXP"]),
    trip("to_central", ("Main St", ["S1"]), ("Central", ["C1", "C2"])),
)


def serve_alerts(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve the schedule, no trip updates, and the alerts."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(ALERTS_URL, content=service_alerts_message(*ALERTS))


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_alert_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the alerts active now, those of each board and those of each row."""
    serve_alerts(aioclient_mock)
    entry = url_feed(*BOARDS, **REALTIME)
    await setup_feed(hass, entry)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_alerts_that_apply(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test which alerts each board and departure counts.

    A board counts those active now that are on a run it shows, or whose
    names (route, direction, stop) meet in a departure it shows, or that
    name only its stops or their station, or only the agency. A departure
    lists those active when it leaves.
    """
    serve_alerts(aioclient_mock)
    await setup_feed(hass, url_feed(*BOARDS, **REALTIME))

    active = hass.states.get("sensor.flex_transit_active_alerts")
    assert active.state == "4"
    assert [alert["id"] for alert in active.attributes["alerts"]] == [
        "main-st",
        "detour",
        "elevator",
        "loc1",
    ]
    for entity_id, headers in (
        (
            "sensor.main_st_service_alerts",
            ["Main St stop closed", "Express detour", "LOC1 delayed"],
        ),
        (
            "sensor.central_station_service_alerts",
            ["Express detour", "Central Station elevator out"],
        ),
        (
            "sensor.main_st_central_service_alerts",
            [
                "Main St stop closed",
                "Express detour",
                "Central Station elevator out",
                "LOC1 delayed",
            ],
        ),
    ):
        state = hass.states.get(entity_id)
        assert [alert["header"] for alert in state.attributes["alerts"]] == headers
        assert state.state == str(len(headers))

    for entity_id, headers in (
        ("sensor.main_st_next_departure", ["Main St stop closed"]),
        ("sensor.main_st_second_departure", ["Main St stop closed", "LOC1 delayed"]),
        ("sensor.main_st_third_departure", ["Main St stop closed", "Express detour"]),
        # LOC2 at 09:05 leaves during the strike.
        (
            "sensor.main_st_central_second_departure",
            [
                "Main St stop closed",
                "Central Station elevator out",
                "Strike this afternoon",
            ],
        ),
    ):
        assert hass.states.get(entity_id).attributes["alerts"] == headers


async def test_no_alert_sensors_without_alerts_source(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed without a service alerts source has no alert sensors."""
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 500)
    await setup_feed(
        hass,
        url_feed(
            BOARDS[0],
            on_demand(
                "town",
                "town",
                {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500},
                "zone.town,500",
            ),
        ),
    )
    assert hass.states.get("sensor.main_st_next_departure").attributes["alerts"] == []
    assert hass.states.get("sensor.main_st_service_alerts") is None
    assert hass.states.get("sensor.flex_transit_active_alerts") is None


def _service_alerts(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return the headers of the alerts a board's service alerts sensor counts."""
    state = hass.states.get(entity_id)
    headers = [alert["header"] for alert in state.attributes["alerts"]]
    assert state.state == str(len(headers))
    return headers


async def test_board_alert_names_meet_in_one_call(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a route and a stop an alert names count where a call joins them.

    Here Local calls at Central Station's platform 2 only: LOC1 skips
    platform 1.
    """
    stop_times = "".join(
        line
        for line in get_fixture_path("gtfs/flex/stop_times.txt", DOMAIN)
        .read_text()
        .splitlines(keepends=True)
        if not line.startswith("LOC1,08:15:00")
    )
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stop_times.txt": stop_times}))
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(
        ALERTS_URL,
        content=service_alerts_message(
            Alert(
                id="c1", header="Local skips platform 1", route_id="LOC", stop_id="C1"
            ),
            Alert(
                id="c2",
                header="Local moved on platform 2",
                route_id="LOC",
                stop_id="C2",
            ),
        ),
    )
    await setup_feed(
        hass,
        url_feed(stop_board("central", "Central Station", ["C1", "C2"]), **REALTIME),
    )
    assert _service_alerts(hass, "sensor.central_station_service_alerts") == [
        "Local moved on platform 2"
    ]


async def test_board_alerts_by_direction(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an alert naming a direction counts where a call that way stops.

    At Central Station, Express leaves toward Depot (direction 0) from
    platform 1 and toward Main St (direction 1) from platform 2, at 08:35:
    later than the board's three departures.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(
        ALERTS_URL,
        content=service_alerts_message(
            Alert(
                id="to-main-st-c2",
                header="Express to Main St: board at the front",
                route_id="EXP",
                direction_id=1,
                stop_id="C2",
            ),
            Alert(
                id="to-main-st-c1",
                header="Express to Main St: platform 1 closed",
                route_id="EXP",
                direction_id=1,
                stop_id="C1",
            ),
            Alert(
                id="to-depot-c2",
                header="Express to Depot: platform 2 closed",
                route_id="EXP",
                direction_id=0,
                stop_id="C2",
            ),
        ),
    )
    await setup_feed(
        hass,
        url_feed(stop_board("central", "Central Station", ["C1", "C2"]), **REALTIME),
    )
    assert _service_alerts(hass, "sensor.central_station_service_alerts") == [
        "Express to Main St: board at the front"
    ]


async def test_alerts_where_no_route_serves(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test alerts at a stop no route serves, and of a trip no route makes.

    A board counts an alert naming only its stop, served or not. A trip
    between stops no route joins counts none: Hospital East has only
    on-demand service, so no route serves both it and Main St.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(
        ALERTS_URL,
        content=service_alerts_message(
            Alert(id="h1", header="Hospital East entrance moved", stop_id="H1"),
            Alert(id="main-st", header="Main St stop closed", stop_id="S1"),
        ),
    )
    await setup_feed(
        hass,
        url_feed(
            stop_board("hospital", "Hospital East", ["H1"]),
            trip("to_hospital", ("Main St", ["S1"]), ("Hospital East", ["H1"])),
            **REALTIME,
        ),
    )
    assert _service_alerts(hass, "sensor.hospital_east_service_alerts") == [
        "Hospital East entrance moved"
    ]
    assert _service_alerts(hass, "sensor.main_st_hospital_east_service_alerts") == []


async def test_trip_routes_read_once_per_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a trip's routes serving both ends are read once per schedule.

    They scope the trip's alerts, and change only with the schedule: polls
    reuse them, and a schedule check reads them again.
    """
    serve_alerts(aioclient_mock)
    asked: list[list[str]] = []
    read = TransitFeedHandle.get_routes_serving_stops

    async def routes_serving_stops(
        self: TransitFeedHandle, stop_ids: Sequence[str]
    ) -> Any:
        asked.append(list(stop_ids))
        return await read(self, stop_ids)

    with patch.object(
        TransitFeedHandle, "get_routes_serving_stops", routes_serving_stops
    ):
        entry = url_feed(*BOARDS, **REALTIME)
        await setup_feed(hass, entry)
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert asked == [["S1"], ["C1", "C2"]]

        freezer.tick(timedelta(hours=24))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.runtime_data.static.last_update_success
    assert asked == [["S1"], ["C1", "C2"], ["S1"], ["C1", "C2"]]
    assert _service_alerts(hass, "sensor.main_st_central_service_alerts") == [
        "Main St stop closed",
        "Express detour",
        "Central Station elevator out",
        "LOC1 delayed",
    ]


async def test_trip_routes_read_while_the_schedule_updates(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a trip's routes read as the schedule updates aren't kept.

    They may be the old schedule's: the next poll reads them again, and
    keeps those.
    """
    serve_alerts(aioclient_mock)
    entry = url_feed(*BOARDS, **REALTIME)
    asked: list[list[str]] = []
    read = TransitFeedHandle.get_routes_serving_stops

    async def routes_serving_stops(
        self: TransitFeedHandle, stop_ids: Sequence[str]
    ) -> Any:
        asked.append(list(stop_ids))
        routes = await read(self, stop_ids)
        if asked == [["S1"], ["C1", "C2"]]:
            # The schedule updates between the trip's reads and their use.
            entry.runtime_data.realtime.async_static_updated()
        return routes

    with patch.object(
        TransitFeedHandle, "get_routes_serving_stops", routes_serving_stops
    ):
        await setup_feed(hass, entry)
        for _ in range(2):
            freezer.tick(timedelta(seconds=61))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
    assert asked == [["S1"], ["C1", "C2"], ["S1"], ["C1", "C2"]]


async def test_board_removed_during_a_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a board removed while a poll reads alerts doesn't break the poll.

    The poll reads the boards it started with; the removal's reload polls
    again without the board.
    """
    serve_alerts(aioclient_mock)
    entry = url_feed(*BOARDS, **REALTIME)
    await setup_feed(hass, entry)
    get_board_alerts = TransitFeedHandle.get_board_alerts

    async def remove_central(
        handle: TransitFeedHandle, queries: Sequence[AlertsQuery]
    ) -> list[list[ServiceAlert]]:
        # Removed while the boards' alerts are read.
        if "central" in entry.subentries:
            hass.config_entries.async_remove_subentry(entry, "central")
        return await get_board_alerts(handle, queries)

    with patch.object(TransitFeedHandle, "get_board_alerts", remove_central):
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert "central" not in entry.subentries
    assert "Unexpected error" not in caplog.text
    assert hass.states.get("sensor.central_station_service_alerts") is None
    assert hass.states.get("sensor.main_st_service_alerts").state == "3"


# Lakeside Transit (mdb-4) with two service alerts sources, buses and rail.
LAKESIDE_ALERTS = (
    "mdb-7,gtfs_rt,sa,CA,Ontario,Toronto,Lakeside Transit,True,Alerts,,,mdb-4,"
    "https://lakeside.example.com/alerts.pb,0,,,,,,,,,,active,,,\n"
    "mdb-8,gtfs_rt,sa,CA,Ontario,Toronto,Lakeside Transit,True,Alerts (rail),,,"
    "mdb-4,https://lakeside.example.com/rail-alerts.pb,0,,,,,,,,,,active,,,\n"
)


async def test_alert_ids_shared_by_two_sources(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a board counts only the alert that applies when two share an id.

    Alert ids are unique only within a source: the rail source's alert 1,
    at a stop the board doesn't have, isn't the bus source's alert 1.
    """
    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN) + LAKESIDE_ALERTS,
        headers={"ETag": '"v1"', "Cache-Control": "max-age=3600"},
    )
    serve_schedule(
        aioclient_mock, "https://files.mobilitydatabase.org/mdb-4/latest.zip"
    )
    aioclient_mock.get(
        "https://lakeside.example.com/trip-updates.pb", content=trip_updates_message()
    )
    aioclient_mock.get(
        "https://lakeside.example.com/rail-trip-updates.pb",
        content=trip_updates_message(),
    )
    aioclient_mock.get(
        "https://lakeside.example.com/alerts.pb",
        content=service_alerts_message(
            Alert(id="1", header="Main St stop closed", stop_id="S1")
        ),
    )
    aioclient_mock.get(
        "https://lakeside.example.com/rail-alerts.pb",
        content=service_alerts_message(
            Alert(id="1", header="Depot platform closed", stop_id="S2")
        ),
    )
    await setup_feed(
        hass,
        MockConfigEntry(
            domain=DOMAIN,
            title="Lakeside Transit – Buses",
            unique_id="mdb-4",
            data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-4"},
            subentries_data=[stop_board("main_st", "Main St", ["S1"])],
        ),
    )
    assert _service_alerts(hass, "sensor.main_st_service_alerts") == [
        "Main St stop closed"
    ]
    assert hass.states.get("sensor.lakeside_transit_buses_active_alerts").state == "2"


async def test_failing_alerts_source_asked_once_per_read(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll asks a failing alerts source once per read.

    It is read with the boards' departures, with the trips', and with the
    feed's alerts. That held before the boards' and trips' alerts joined
    the feed's in one call: with none feed-wide, none were read for them.
    The batching shows with a working source beside the failing one (see
    test_failing_one_of_two_alerts_sources_asked_once_for_the_boards).
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(ALERTS_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    await setup_feed(hass, url_feed(*BOARDS, **REALTIME))
    aioclient_mock.clear_requests()
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(ALERTS_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    requested = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert requested.count(ALERTS_URL) == 3


async def test_row_alerts_kept_without_feed_wide_alerts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a board keeps its departures' alerts when the alerts read has none.

    The alerts source failing after the departures were read, say: the
    alerts on the departures shown still count, each once.
    """
    serve_alerts(aioclient_mock)

    async def no_alerts(
        self: TransitFeedHandle, queries: Sequence[AlertsQuery]
    ) -> list[list[ServiceAlert]]:
        return [[] for _ in queries]

    with patch.object(TransitFeedHandle, "get_board_alerts", no_alerts):
        await setup_feed(hass, url_feed(*BOARDS, **REALTIME))
    assert _service_alerts(hass, "sensor.main_st_service_alerts") == [
        "Main St stop closed",
        "LOC1 delayed",
        "Express detour",
    ]


async def test_failing_one_of_two_alerts_sources_asked_once_for_the_boards(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing source beside a working one is asked once for the boards.

    The boards' scoped alerts are read with the feed's in one call: the
    failing source is asked with the departures, and once for the alerts.
    """
    rail_alerts = "https://lakeside.example.com/rail-alerts.pb"

    def serve_realtime() -> None:
        for url in (
            "https://lakeside.example.com/trip-updates.pb",
            "https://lakeside.example.com/rail-trip-updates.pb",
        ):
            aioclient_mock.get(url, content=trip_updates_message())
        aioclient_mock.get(
            "https://lakeside.example.com/alerts.pb",
            content=service_alerts_message(
                Alert(id="1", header="Main St stop closed", stop_id="S1")
            ),
        )
        aioclient_mock.get(rail_alerts, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN) + LAKESIDE_ALERTS,
        headers={"ETag": '"v1"', "Cache-Control": "max-age=3600"},
    )
    serve_schedule(
        aioclient_mock, "https://files.mobilitydatabase.org/mdb-4/latest.zip"
    )
    serve_realtime()
    await setup_feed(
        hass,
        MockConfigEntry(
            domain=DOMAIN,
            title="Lakeside Transit – Buses",
            unique_id="mdb-4",
            data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-4"},
            subentries_data=[
                stop_board("main_st", "Main St", ["S1"]),
                stop_board("central", "Central Station", ["C1", "C2"]),
            ],
        ),
    )
    assert _service_alerts(hass, "sensor.main_st_service_alerts") == [
        "Main St stop closed"
    ]
    aioclient_mock.clear_requests()
    serve_realtime()
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    requested = [str(call[1]) for call in aioclient_mock.mock_calls]
    # The library shares a failed fetch within one call: the departures', and
    # the alerts' of the feed and both boards.
    assert requested.count(rail_alerts) == 2


async def test_stop_alert_on_a_board_without_departures(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an alert naming only a board's stop shows while another source fails.

    The board's headsign matches no departure, so only its scoped read can
    find the working source's alert; the rail source failing doesn't skip
    that read.
    """
    for url in (
        "https://lakeside.example.com/trip-updates.pb",
        "https://lakeside.example.com/rail-trip-updates.pb",
    ):
        aioclient_mock.get(url, content=trip_updates_message())
    aioclient_mock.get(
        "https://lakeside.example.com/alerts.pb",
        content=service_alerts_message(
            Alert(id="1", header="Main St stop closed", stop_id="S1")
        ),
    )
    aioclient_mock.get(
        "https://lakeside.example.com/rail-alerts.pb",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN) + LAKESIDE_ALERTS,
        headers={"ETag": '"v1"', "Cache-Control": "max-age=3600"},
    )
    serve_schedule(
        aioclient_mock, "https://files.mobilitydatabase.org/mdb-4/latest.zip"
    )
    await setup_feed(
        hass,
        MockConfigEntry(
            domain=DOMAIN,
            title="Lakeside Transit – Buses",
            unique_id="mdb-4",
            data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-4"},
            subentries_data=[
                stop_board("main_st", "Main St", ["S1"], headsigns=["Nowhere"]),
            ],
        ),
    )
    assert hass.states.get("sensor.main_st_next_departure").state == "unknown"
    assert _service_alerts(hass, "sensor.main_st_service_alerts") == [
        "Main St stop closed"
    ]
