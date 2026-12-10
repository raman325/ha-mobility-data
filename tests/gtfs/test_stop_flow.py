"""Tests for adding and reconfiguring GTFS stop boards."""

from http import HTTPStatus
import sqlite3
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from aiomobilitydatabase.feeds import TransitFeedHandle
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    get_fixture_path,
    get_schema_suggested_value,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import SOURCE_USER, ConfigSubentry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_ZONE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gtfs.const import (
    CONF_HEADSIGNS,
    CONF_ROUTE_IDS,
    CONF_STATION_ID,
    CONF_STOP_IDS,
    SUBENTRY_TYPE_STOP,
)
from custom_components.mobility_data.gtfs.subentry_flows import headsign_choices
from tests import serve_catalog

from . import (
    CENTRAL,
    HOSPITAL,
    LATEST_URL,
    MAIN_ST,
    MANY_STOPS,
    PLATFORM_1,
    PLATFORM_2,
    STATIC_URL,
    UNLOCATED_PLATFORM_STOPS,
    add_subentry,
    gtfs_zip,
    refreshed,
    serve_schedule,
    set_zone,
)

CENTRAL_BOARD = '[["C1","C2"],["EXP"],["Depot"]]'
# The fixture's stations, nearest first from Central Station and Main St.
FROM_CENTRAL = [
    ("CENTRAL", "Central Station (0.0 km)"),
    ("S1", "Main St (0.7 km SE)"),
    ("S2", "Depot (2.1 km NW)"),
    ("H1", "Hospital East (2.2 km W)"),
    ("H2", "Hospital West (3.0 km W)"),
]
FROM_MAIN_ST = [
    ("S1", "Main St (0.0 km)"),
    ("CENTRAL", "Central Station (0.7 km NW)"),
    ("H1", "Hospital East (2.8 km NW)"),
    ("S2", "Depot (2.8 km NW)"),
    ("H2", "Hospital West (3.5 km W)"),
]
ZONE_AT_MAIN_ST = {
    EntityStateAttribute.LATITUDE: MAIN_ST[0],
    EntityStateAttribute.LONGITUDE: MAIN_ST[1],
}


def _options(result: dict, key: str) -> list[tuple[str, str]]:
    """Return a select field's options as (value, label) pairs."""
    for field, selector in result["data_schema"].schema.items():
        if field == key:
            return [
                (option["value"], option["label"])
                for option in selector.config["options"]
            ]
    raise KeyError(key)


async def _start(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_STOP), context={"source": SOURCE_USER}
    )


async def test_add_stop_in_a_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a station near a zone is picked, then routes and headsigns narrow it.

    The zone step starts at Home. The stations nearest the zone's center
    are listed nearest first, whatever the zone's own radius, with the
    distance and direction to each one's nearest platform: none so close
    it shows as 0.0.
    """
    set_zone(hass, "zone.central", CENTRAL, 10)
    result = await _start(hass, init_url_entry)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["zone", "location"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "zone"}
    )
    assert result["step_id"] == "zone"
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_ZONE)
        == "zone.home"
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.central"}
    )
    assert result["step_id"] == "stop"
    assert _options(result, CONF_STATION_ID) == FROM_CENTRAL

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "CENTRAL"}
    )
    assert result["step_id"] == "routes"
    assert _options(result, CONF_ROUTE_IDS) == [
        ("EXP", "2 Express"),
        ("LOC", "3 Local"),
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["EXP"]}
    )
    assert result["step_id"] == "headsigns"
    assert _options(result, CONF_HEADSIGNS) == [
        ("Depot", "Depot"),
        ("Main St", "Main St"),
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_HEADSIGNS: ["Depot"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "Central Station"
    assert subentry.unique_id == CENTRAL_BOARD
    assert subentry.data == {
        CONF_STOP_IDS: ["C1", "C2"],
        CONF_NAME: "Central Station",
        CONF_ROUTE_IDS: ["EXP"],
        CONF_HEADSIGNS: ["Depot"],
    }


async def test_add_stop_on_the_map(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a station near a spot on the map is added without filters.

    The map starts at home and asks for no radius or name: the board is
    named after its station.
    """
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    assert result["step_id"] == "location"
    assert list(result["data_schema"].schema) == [CONF_LOCATION]
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == {
        CONF_LATITUDE: 40.7,
        CONF_LONGITUDE: -74.0,
    }

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert _options(result, CONF_STATION_ID) == FROM_MAIN_ST
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S1"}
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    # Local shows its own headsign at Main St.
    assert _options(result, CONF_HEADSIGNS) == [
        ("Central & Depot", "Central & Depot"),
        ("Depot", "Depot"),
        ("Main St", "Main St"),
    ]
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "Main St"
    assert subentry.unique_id == '[["S1"],[],[]]'
    assert subentry.data == {
        CONF_STOP_IDS: ["S1"],
        CONF_NAME: "Main St",
        CONF_ROUTE_IDS: [],
        CONF_HEADSIGNS: [],
    }


async def test_stop_without_service_skips_the_filters(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a stop no scheduled trip serves has nothing to narrow, so it's added."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: HOSPITAL[0], CONF_LONGITUDE: HOSPITAL[1]}},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "H1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_ROUTE_IDS] == []
    assert subentry.data[CONF_HEADSIGNS] == []


async def test_stations_sharing_a_name_are_told_apart(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test stations with the same name are labelled with their ids.

    Equally far, they are listed by id.
    """
    stops = (
        "stop_id,stop_name,stop_lat,stop_lon\n"
        "H1,Hospital,41.010,-87.030\n"
        "H2,Hospital,41.010,-87.040\n"
    )
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": stops}))
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await _start(hass, url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: HOSPITAL[0], CONF_LONGITUDE: HOSPITAL[1]}},
    )
    assert _options(result, CONF_STATION_ID) == [
        ("H1", "Hospital · H1 (0.4 km E)"),
        ("H2", "Hospital · H2 (0.4 km W)"),
    ]


async def test_no_stations_with_a_position(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed without a station with a position aborts before a pick.

    No zone or spot could list one.
    """
    with patch.object(TransitFeedHandle, "stations_nearest", return_value=[]):
        result = await _start(hass, init_url_entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_stations"


async def test_one_station_is_enough(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed with one station with a position lists it for a board.

    Unlike a trip, a board needs only the station it watches.
    """
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await _start(hass, init_url_entry)
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
        )
    assert result["step_id"] == "stop"
    assert _options(result, CONF_STATION_ID) == [("S1", "Main St (0.0 km)")]


@pytest.mark.parametrize(
    ("step", "user_input"),
    [
        ("zone", {CONF_ZONE: "zone.pin"}),
        (
            "location",
            {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
        ),
    ],
)
async def test_stations_lost_while_the_flow_is_open(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    step: str,
    user_input: dict[str, Any],
) -> None:
    """Test a feed refreshed to no station with a position aborts the pick."""
    hass.states.async_set("zone.pin", "0", ZONE_AT_MAIN_ST)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    with patch.object(TransitFeedHandle, "stations_nearest", return_value=[]):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_stations"


@pytest.mark.parametrize(
    ("state", "attributes", "error"),
    [
        pytest.param(None, None, "zone_not_found", id="zone_not_found"),
        pytest.param(
            "0",
            {ZoneEntityStateAttribute.RADIUS: 100},
            "zone_unplaceable",
            id="no_position",
        ),
        pytest.param(
            "0",
            {EntityStateAttribute.LATITUDE: 91, EntityStateAttribute.LONGITUDE: -87.0},
            "zone_unplaceable",
            id="past_a_pole",
        ),
        pytest.param(
            STATE_UNAVAILABLE, ZONE_AT_MAIN_ST, "zone_unplaceable", id="unavailable"
        ),
    ],
)
async def test_zone_must_be_placeable(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    state: str | None,
    attributes: dict[str, Any] | None,
    error: str,
) -> None:
    """Test a zone that is gone, or can't be placed, asks again.

    Its radius plays no part: a zone without one is placed at its center.
    """
    if state is not None:
        hass.states.async_set("zone.town", state, attributes)
    hass.states.async_set("zone.pin", "0", {**ZONE_AT_MAIN_ST})
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.town"}
    )
    assert result["step_id"] == "zone"
    assert result["errors"] == {CONF_ZONE: error}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.pin"}
    )
    assert _options(result, CONF_STATION_ID) == FROM_MAIN_ST


async def test_the_nearest_25_are_listed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test only the 25 stations nearest are listed, in the unit system."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": MANY_STOPS}))
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await _start(hass, url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    options = _options(result, CONF_STATION_ID)
    assert len(options) == 25
    assert options[:7] == [
        ("S1", "Main St (0.0 mi)"),
        ("N01", "North 1 (0.1 mi N)"),
        ("N02", "North 2 (0.2 mi N)"),
        ("N03", "North 3 (0.3 mi N)"),
        ("N04", "North 4 (0.4 mi N)"),
        ("CENTRAL", "Central Station (0.4 mi NW)"),
        ("N05", "North 5 (0.5 mi N)"),
    ]
    # North 22, 3,520 m away, is the 26th, then Hospital West, 3,536 m.
    assert options[-1] == ("N21", "North 21 (2.1 mi N)")


async def test_near_and_far_stations_in_distance_order(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test stations tens and hundreds of kilometers away are listed by distance."""
    stops = get_fixture_path("gtfs/flex/stops.txt", DOMAIN).read_text() + (
        "F1,Far North,41.5,-87.0,,\n"
        "F2,Farther North,42.0,-87.0,,\n"
        "F3,Far South,39.5,-87.0,,\n"
    )
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": stops}))
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await _start(hass, url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_LOCATION: {CONF_LATITUDE: 41.3, CONF_LONGITUDE: -87.0}}
    )
    assert _options(result, CONF_STATION_ID) == [
        ("F1", "Far North (22.2 km N)"),
        ("S2", "Depot (31.2 km S)"),
        ("H1", "Hospital East (32.3 km S)"),
        ("H2", "Hospital West (32.4 km S)"),
        ("CENTRAL", "Central Station (32.8 km S)"),
        ("S1", "Main St (33.4 km S)"),
        ("F2", "Farther North (77.8 km N)"),
        ("F3", "Far South (200.2 km S)"),
    ]


async def test_stations_far_away_are_listed(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the nearest stations are listed even when all are 1,000 km away."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0}},
    )
    assert _options(result, CONF_STATION_ID) == [
        ("S1", "Main St (1092.9 km W)"),
        ("CENTRAL", "Central Station (1093.3 km W)"),
        ("S2", "Depot (1094.5 km W)"),
        ("H1", "Hospital East (1095.4 km W)"),
        ("H2", "Hospital West (1096.2 km W)"),
    ]


async def test_not_ready_until_the_schedule_opens(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test boards can't be added before the feed is loaded and its schedule open."""
    catalog_entry.add_to_hass(hass)
    result = await _start(hass, catalog_entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"

    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await _start(hass, catalog_entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_stop_already_configured(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the same station with the same filters can't be added twice."""
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["S1"],
            CONF_NAME: "Main St",
            CONF_ROUTE_IDS: [],
            CONF_HEADSIGNS: [],
        },
        subentry_id="main_st",
        title="Main St",
        unique_id='[["S1"],[],[]]',
    )
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S1"}
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_stop(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test reconfiguring asks for the routes and headsigns again, as they are."""
    subentry_id = "central"
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["C1", "C2"],
            CONF_NAME: "Central Station",
            CONF_ROUTE_IDS: ["EXP"],
            CONF_HEADSIGNS: ["Depot"],
        },
        subentry_id=subentry_id,
        title="Central Station",
        unique_id=CENTRAL_BOARD,
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["step_id"] == "routes"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ROUTE_IDS) == ["EXP"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["LOC"]}
    )
    assert result["step_id"] == "headsigns"
    # Depot is still served on the Local; Main St never was.
    assert _options(result, CONF_HEADSIGNS) == [("Depot", "Depot")]
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_HEADSIGNS) == [
        "Depot"
    ]

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = init_url_entry.subentries[subentry_id]
    assert subentry.title == "Central Station"
    assert subentry.unique_id == '[["C1","C2"],["LOC"],[]]'
    assert subentry.data == {
        CONF_STOP_IDS: ["C1", "C2"],
        CONF_NAME: "Central Station",
        CONF_ROUTE_IDS: ["LOC"],
        CONF_HEADSIGNS: [],
    }


@pytest.mark.usefixtures("no_stop_scan")
async def test_station_stored_with_all_its_platforms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test a station picked near one platform stores the whole station.

    Its third platform has no position: it plays no part in the distance,
    but the board gets it too. Picked near the second platform, the
    station is found added.
    """
    serve_schedule(
        aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": UNLOCATED_PLATFORM_STOPS})
    )
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    for platform, expected in (
        (PLATFORM_1, FlowResultType.CREATE_ENTRY),
        (PLATFORM_2, FlowResultType.ABORT),
    ):
        result = await _start(hass, url_entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_LOCATION: {
                    CONF_LATITUDE: platform[0],
                    CONF_LONGITUDE: platform[1],
                }
            },
        )
        assert _options(result, CONF_STATION_ID)[0] == (
            "CENTRAL",
            "Central Station (0.0 km)",
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "CENTRAL"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is expected
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "already_configured"
    [subentry] = url_entry.subentries.values()
    assert subentry.data[CONF_STOP_IDS] == ["C1", "C2", "C3"]


async def test_reconfigure_stop_without_service(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board whose stops no route serves, with no route stored.

    There is no route to pick, so the flow goes on to the headsigns: the
    stored one is offered and picked, and can be cleared.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["H1"],
            CONF_NAME: "Hospital East",
            CONF_ROUTE_IDS: [],
            CONF_HEADSIGNS: ["Depot"],
        },
        subentry_id="hospital",
        title="Hospital East",
        unique_id='[["H1"],[],["Depot"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "hospital")
    assert result["step_id"] == "headsigns"
    assert _options(result, CONF_HEADSIGNS) == [("Depot", "Depot")]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HEADSIGNS) == ["Depot"]

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["hospital"].data == {
        CONF_STOP_IDS: ["H1"],
        CONF_NAME: "Hospital East",
        CONF_ROUTE_IDS: [],
        CONF_HEADSIGNS: [],
    }


async def test_reconfigure_keeps_routes_no_longer_served(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a stored route and headsign the stop no longer has stay offered.

    No route serves the hospital now: its stored route and headsign are
    offered and picked as stored, so saving them unchanged keeps the board
    narrowed instead of widening it to every route and headsign.
    """
    data = {
        CONF_STOP_IDS: ["H1"],
        CONF_NAME: "Hospital East",
        CONF_ROUTE_IDS: ["DEV"],
        CONF_HEADSIGNS: ["Depot"],
    }
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        data,
        subentry_id="hospital",
        title="Hospital East",
        unique_id='[["H1"],["DEV"],["Depot"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "hospital")
    assert result["step_id"] == "routes"
    assert _options(result, CONF_ROUTE_IDS) == [("DEV", "1 Deviated Line")]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ROUTE_IDS) == ["DEV"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["step_id"] == "headsigns"
    assert _options(result, CONF_HEADSIGNS) == [("Depot", "Depot")]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HEADSIGNS) == ["Depot"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_HEADSIGNS: ["Depot"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["hospital"].data == data


async def test_reconfigure_keeps_a_headsign_no_longer_served(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a stored headsign the routes no longer show stays offered.

    It is offered beside those shown now and picked as stored, so saving
    unchanged keeps it.
    """
    data = {
        CONF_STOP_IDS: ["C1", "C2"],
        CONF_NAME: "Central Station",
        CONF_ROUTE_IDS: ["EXP"],
        CONF_HEADSIGNS: ["Airport"],
    }
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        data,
        subentry_id="central",
        title="Central Station",
        unique_id='[["C1","C2"],["EXP"],["Airport"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "central")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["EXP"]}
    )
    assert result["step_id"] == "headsigns"
    assert _options(result, CONF_HEADSIGNS) == [
        ("Airport", "Airport"),
        ("Depot", "Depot"),
        ("Main St", "Main St"),
    ]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HEADSIGNS) == ["Airport"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_HEADSIGNS: ["Airport"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["central"].data == data


@pytest.mark.parametrize(
    ("stored_routes", "unique_id"),
    [
        pytest.param(["EXP"], '[["C1","C2"],["EXP"],["Main St"]]', id="other_route"),
        pytest.param([], '[["C1","C2"],[],["Main St"]]', id="every_route"),
    ],
)
async def test_reconfigure_unpicks_a_headsign_of_an_unpicked_route(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    stored_routes: list[str],
    unique_id: str,
) -> None:
    """Test a stored headsign only an unpicked route shows isn't picked.

    Main St is shown on the Express only: narrowed to the Local, which
    serves the station, it is still offered but not picked, so saving
    unchanged doesn't store a filter matching nothing.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["C1", "C2"],
            CONF_NAME: "Central Station",
            CONF_ROUTE_IDS: stored_routes,
            CONF_HEADSIGNS: ["Main St"],
        },
        subentry_id="central",
        title="Central Station",
        unique_id=unique_id,
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "central")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["LOC"]}
    )
    assert result["step_id"] == "headsigns"
    assert _options(result, CONF_HEADSIGNS) == [
        ("Depot", "Depot"),
        ("Main St", "Main St"),
    ]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HEADSIGNS) == []

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["central"].data[CONF_HEADSIGNS] == []


@pytest.mark.parametrize(
    ("route_ids", "unique_id"),
    [
        pytest.param(["DEV"], '[["C1","C2"],["DEV"],["Main St"]]', id="gone"),
        pytest.param(
            ["DEV", "LOC"], '[["C1","C2"],["DEV","LOC"],["Main St"]]', id="mixed"
        ),
    ],
)
async def test_reconfigure_keeps_headsigns_while_a_route_is_gone(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    route_ids: list[str],
    unique_id: str,
) -> None:
    """Test a picked route that doesn't serve the station keeps the headsigns.

    The Deviated Line doesn't serve Central now, so what it shows there
    when it's back isn't known: Main St stays offered and picked, the form
    is shown, and saving unchanged keeps it.
    """
    data = {
        CONF_STOP_IDS: ["C1", "C2"],
        CONF_NAME: "Central Station",
        CONF_ROUTE_IDS: route_ids,
        CONF_HEADSIGNS: ["Main St"],
    }
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        data,
        subentry_id="central",
        title="Central Station",
        unique_id=unique_id,
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "central")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: route_ids}
    )
    assert result["step_id"] == "headsigns"
    assert ("Main St", "Main St") in _options(result, CONF_HEADSIGNS)
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_HEADSIGNS) == ["Main St"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_HEADSIGNS: ["Main St"]}
    )
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["central"].data == data


async def test_reconfigure_skips_headsigns_with_none_to_offer(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a reconfigure with no headsign to offer skips their form.

    The offer holds every stored headsign, so with none offered there's
    none stored to keep: the board is saved after its routes.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["H1"],
            CONF_NAME: "Hospital East",
            CONF_ROUTE_IDS: ["DEV"],
            CONF_HEADSIGNS: [],
        },
        subentry_id="hospital",
        title="Hospital East",
        unique_id='[["H1"],["DEV"],[]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "hospital")
    assert result["step_id"] == "routes"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["hospital"].data[CONF_ROUTE_IDS] == []
    assert init_url_entry.subentries["hospital"].data[CONF_HEADSIGNS] == []


async def test_reconfigure_with_nothing_to_change(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a reconfigure with no route or headsign to offer aborts.

    Nothing serves the station and nothing is stored: the flow says so
    instead of ending without showing anything.
    """
    data = {
        CONF_STOP_IDS: ["H1"],
        CONF_NAME: "Hospital East",
        CONF_ROUTE_IDS: [],
        CONF_HEADSIGNS: [],
    }
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        data,
        subentry_id="hospital",
        title="Hospital East",
        unique_id='[["H1"],[],[]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "hospital")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "nothing_to_change"
    assert init_url_entry.subentries["hospital"].data == data


# The Central fixture: what each route serving the station shows there.
CENTRAL_HEADSIGNS = {"EXP": {"Depot", "Main St"}, "LOC": {"Depot"}}


@pytest.mark.parametrize(
    ("route_ids", "stored", "offered", "picked"),
    [
        pytest.param(
            [],
            ["Main St", "Airport"],
            {"Depot", "Main St", "Airport"},
            ["Main St", "Airport"],
            id="every_route",
        ),
        pytest.param(["DEV"], ["Main St"], {"Main St"}, ["Main St"], id="gone"),
        pytest.param(
            ["DEV", "LOC"],
            ["Main St"],
            {"Depot", "Main St"},
            ["Main St"],
            id="gone_and_serving",
        ),
        pytest.param(
            ["LOC"], ["Depot"], {"Depot"}, ["Depot"], id="picked_and_unpicked"
        ),
        pytest.param(
            ["LOC"], ["Main St"], {"Depot", "Main St"}, [], id="unpicked_only"
        ),
        pytest.param(
            ["LOC"], ["Airport"], {"Depot", "Airport"}, ["Airport"], id="none_shows"
        ),
        pytest.param(["EXP"], [], {"Depot", "Main St"}, [], id="new_board"),
    ],
)
def test_headsign_choices(
    route_ids: list[str],
    stored: list[str],
    offered: set[str],
    picked: list[str],
) -> None:
    """Test which headsigns a board offers and picks."""
    anywhere = set().union(*CENTRAL_HEADSIGNS.values())
    shown = (
        set().union(*(CENTRAL_HEADSIGNS.get(route_id, set()) for route_id in route_ids))
        if route_ids
        else anywhere
    )
    assert headsign_choices(
        shown, anywhere, set(CENTRAL_HEADSIGNS), route_ids, stored
    ) == (offered, picked)


@pytest.mark.parametrize(
    ("route_ids", "reads"),
    [
        pytest.param([], [(("C1", "C2"), None)], id="every_route"),
        pytest.param(
            ["DEV", "LOC"],
            [(("C1", "C2"), None), (("C1", "C2"), ("LOC",))],
            id="picked",
        ),
        pytest.param(["DEV"], [(("C1", "C2"), None)], id="none_serving"),
    ],
)
async def test_headsigns_read_once_for_the_whole_station(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    route_ids: list[str],
    reads: list[tuple[tuple[str, ...], tuple[str, ...] | None]],
) -> None:
    """Test the headsigns are read for all the station's platforms at once.

    Once for every route, and once for the picked routes serving the
    station (the Local; the Deviated Line doesn't serve Central), never
    per platform or per route. With no picked route serving it, the
    library reads nothing for an empty route filter.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_STOP,
        {
            CONF_STOP_IDS: ["C1", "C2"],
            CONF_NAME: "Central Station",
            CONF_ROUTE_IDS: ["DEV"],
            CONF_HEADSIGNS: ["Main St"],
        },
        subentry_id="central",
        title="Central Station",
        unique_id='[["C1","C2"],["DEV"],["Main St"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "central")
    with (
        patch.object(
            TransitFeedHandle,
            "get_headsigns_serving_stops",
            autospec=True,
            side_effect=TransitFeedHandle.get_headsigns_serving_stops,
        ) as stop_set_reads,
        patch.object(
            TransitFeedHandle,
            "get_headsigns_serving",
            side_effect=AssertionError("headsigns read one stop at a time"),
        ),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_ROUTE_IDS: route_ids}
        )
    assert result["step_id"] == "headsigns"
    assert [
        (
            tuple(call.args[1]),
            None if (picked := call.kwargs.get("route_ids")) is None else tuple(picked),
        )
        for call in stop_set_reads.call_args_list
        if call.kwargs.get("route_ids") != []
    ] == reads


async def test_feed_closed_during_the_flow(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed a reload closes under the flow's reads aborts as not ready."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    init_url_entry.runtime_data.static.data.close()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_feed_closed_before_the_headsigns(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed closed before the headsigns are read aborts as not ready."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S1"}
    )
    assert result["step_id"] == "routes"
    init_url_entry.runtime_data.static.data.close()
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_other_index_error_is_not_a_closed_feed(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test an index error other than the feed being closed isn't read as one.

    Only the library's closed-feed error aborts the flow as not ready.
    """
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    with (
        patch.object(
            TransitFeedHandle,
            "get_routes_serving_stops",
            side_effect=sqlite3.ProgrammingError("Incorrect number of bindings"),
        ),
        pytest.raises(sqlite3.ProgrammingError),
    ):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )


async def test_reconfigure_not_ready(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test a board can't be changed before the feed's schedule opens."""
    catalog_entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        catalog_entry,
        ConfigSubentry(
            data=MappingProxyType(
                {
                    CONF_STOP_IDS: ["S1"],
                    CONF_NAME: "Main St",
                    CONF_ROUTE_IDS: [],
                    CONF_HEADSIGNS: [],
                }
            ),
            subentry_id="main_st",
            subentry_type=SUBENTRY_TYPE_STOP,
            title="Main St",
            unique_id='[["S1"],[],[]]',
        ),
    )
    result = await catalog_entry.start_subentry_reconfigure_flow(hass, "main_st")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_reconfigure_to_another_boards_filters(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board can't be narrowed to the filters another board has."""
    for subentry_id, route_ids, unique_id in (
        ("all", [], '[["S1"],[],[]]'),
        ("express", ["EXP"], '[["S1"],["EXP"],[]]'),
    ):
        await add_subentry(
            hass,
            init_url_entry,
            SUBENTRY_TYPE_STOP,
            {
                CONF_STOP_IDS: ["S1"],
                CONF_NAME: "Main St",
                CONF_ROUTE_IDS: route_ids,
                CONF_HEADSIGNS: [],
            },
            subentry_id=subentry_id,
            title="Main St",
            unique_id=unique_id,
        )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "express")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: []}
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert init_url_entry.subentries["express"].data[CONF_ROUTE_IDS] == ["EXP"]


async def test_station_read_again_when_picked(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a station picked is read again from the feed, which may have refreshed.

    One gone lists the stations again from the same spot, with an error;
    one still there is stored with the platforms it has now.
    """
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert _options(result, CONF_STATION_ID) == FROM_MAIN_ST
    with refreshed(init_url_entry, removed=("S1",), regrouped={"CENTRAL": ("C2",)}):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
        assert result["step_id"] == "stop"
        assert result["errors"] == {"base": "station_gone"}
        assert _options(result, CONF_STATION_ID) == FROM_MAIN_ST[1:]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "CENTRAL"}
        )
    assert result["step_id"] == "routes"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_STOP_IDS] == ["C2"]
