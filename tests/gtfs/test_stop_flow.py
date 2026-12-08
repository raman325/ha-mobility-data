"""Tests for adding and reconfiguring GTFS stop boards."""

from http import HTTPStatus
import sqlite3
from types import MappingProxyType
from unittest.mock import patch

from aiomobilitydatabase.feeds import TransitFeedHandle
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import SOURCE_USER, ConfigSubentry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_ZONE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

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
    PLATFORM_1,
    PLATFORM_2,
    STATIC_URL,
    add_subentry,
    gtfs_zip,
    serve_schedule,
    set_zone,
)

CENTRAL_BOARD = '[["C1","C2"],["EXP"],["Depot"]]'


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
    """Test a station in a zone is picked, then routes and headsigns narrow it."""
    set_zone(hass, "zone.central", CENTRAL, 300)
    result = await _start(hass, init_url_entry)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["zone", "location"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.central"}
    )
    assert result["step_id"] == "stop"
    assert _options(result, CONF_STATION_ID) == [("CENTRAL", "Central Station")]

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
    """Test a station on the map is added without filters.

    The map starts at home with a 1 km radius and asks for no name: the
    board is named after its station.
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
        CONF_RADIUS: 1000,
    }

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert _options(result, CONF_STATION_ID) == [
        ("CENTRAL", "Central Station"),
        ("S1", "Main St"),
    ]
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
    """Test stations with the same name are labelled with their ids."""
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
        ("H1", "Hospital (H1)"),
        ("H2", "Hospital (H2)"),
    ]


async def test_no_stops_in_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone or map circle without stations asks again."""
    set_zone(hass, "zone.home", (40.7, -74.0), 100)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.home"}
    )
    assert result["step_id"] == "zone"
    assert result["errors"] == {"base": "no_stops_in_zone"}

    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_LOCATION: {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0}}
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_stops_in_zone"}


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
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a circle around one platform stores the whole station.

    A 10 m circle holds only one of Central Station's platforms; the board
    gets both, so a circle around the other platform finds it added.
    """
    for platform, expected in (
        (PLATFORM_1, FlowResultType.CREATE_ENTRY),
        (PLATFORM_2, FlowResultType.ABORT),
    ):
        result = await _start(hass, init_url_entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_LOCATION: {
                    CONF_LATITUDE: platform[0],
                    CONF_LONGITUDE: platform[1],
                    CONF_RADIUS: 10,
                }
            },
        )
        assert _options(result, CONF_STATION_ID) == [("CENTRAL", "Central Station")]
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
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_STOP_IDS] == ["C1", "C2"]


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
