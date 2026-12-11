"""Tests for adding GTFS trips."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE, CONF_ZONE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.gtfs.const import (
    CONF_DESTINATION_NAME,
    CONF_DESTINATION_STOP_IDS,
    CONF_ORIGIN_NAME,
    CONF_ORIGIN_STOP_IDS,
    CONF_STATION_ID,
    SUBENTRY_TYPE_TRIP,
)

from . import (
    CENTRAL,
    DEPOT,
    MAIN_ST,
    MANY_STOPS,
    PLATFORM_2,
    STATIC_URL,
    UNLOCATED_PLATFORM_STOPS,
    gtfs_zip,
    refreshed,
    serve_schedule,
    set_zone,
)

MAIN_ST_SPOT = {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}}
DEPOT_SPOT = {CONF_LOCATION: {CONF_LATITUDE: DEPOT[0], CONF_LONGITUDE: DEPOT[1]}}


def _options(result: dict) -> list[tuple[str, str]]:
    """Return the stations listed, as (value, label) pairs."""
    selector = result["data_schema"].schema[CONF_STATION_ID]
    return [(option["value"], option["label"]) for option in selector.config["options"]]


async def _pick_origin(
    hass: HomeAssistant, entry: MockConfigEntry, station_id: str
) -> dict:
    """Start a trip at a station near Main St, picked on the map."""
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["origin_zone", "origin_location"]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    assert list(result["data_schema"].schema) == [CONF_LOCATION]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert result["step_id"] == "origin_station"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: station_id}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "destination"
    assert result["menu_options"] == ["destination_zone", "destination_location"]
    return result


async def test_add_trip(hass: HomeAssistant, init_url_entry: MockConfigEntry) -> None:
    """Test a trip from a station on the map to a station in a zone."""
    set_zone(hass, "zone.depot", DEPOT, 300)
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.depot"}
    )
    assert result["step_id"] == "destination_station"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "Main St → Depot"
    assert subentry.unique_id == '[["S1"],["S2"]]'
    assert subentry.data == {
        CONF_ORIGIN_STOP_IDS: ["S1"],
        CONF_ORIGIN_NAME: "Main St",
        CONF_DESTINATION_STOP_IDS: ["S2"],
        CONF_DESTINATION_NAME: "Depot",
    }


async def test_origin_in_a_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the origin can be picked in a zone too."""
    set_zone(hass, "zone.central", CENTRAL, 300)
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.central"}
    )
    assert result["step_id"] == "origin_station"


async def test_destination_leaves_out_the_origin(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a trip can't end at the station it starts from.

    The origin isn't listed as a destination.
    """
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert result["step_id"] == "destination_station"
    assert _options(result) == [
        ("CENTRAL", "Central Station (0.7 km NW)"),
        ("H1", "Hospital East (2.8 km NW)"),
        ("S2", "Depot (2.8 km NW)"),
        ("H2", "Hospital West (3.5 km W)"),
    ]


async def test_one_station_aborts_before_a_pick(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed with only one station with a position aborts at once.

    A trip needs two.
    """
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_init(
            (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP),
            context={"source": SOURCE_USER},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "one_station"


async def test_one_station_left_at_the_origin_spot(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed refreshed to one station after the menu; aborts at the spot.

    Origins aren't listed: the only one could only fail as the trip's
    origin, with nowhere to go.
    """
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], MAIN_ST_SPOT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "one_station"


async def test_one_station_left_when_the_origin_picked_is_gone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a picked origin gone with one station left aborts, listing no origins.

    The origins listed again would offer only the one left, which could
    only fail as the trip's origin.
    """
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], MAIN_ST_SPOT
    )
    assert result["step_id"] == "origin_station"
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S2"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "one_station"


async def test_no_destination_besides_the_origin(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed refreshed to no station but the origin aborts at the destination."""
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], MAIN_ST_SPOT
    )
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "same_station"


async def test_origin_without_a_position_at_the_destination(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed refreshed to only the origin, without a position, aborts as none.

    The origin is still in the schedule, but with no station with a
    position left, not even the origin, there is none to pick.
    """
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    with refreshed(
        init_url_entry, removed=("CENTRAL", "S2", "H1", "H2"), unlocated=("S1",)
    ):
        assert "S1" in init_url_entry.runtime_data.static.data.stations_by_id
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], DEPOT_SPOT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_stations"


async def test_destination_lists_25_besides_the_origin(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test the destination lists 25 stations though the origin is among them."""
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": MANY_STOPS}))
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await _pick_origin(hass, url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    options = _options(result)
    assert len(options) == 25
    assert "S1" not in dict(options)
    assert options[0] == ("N01", "North 1 (0.2 km N)")
    # In Main St's place: North 22, 3.52 km away, before Hospital West, 3.54.
    assert options[-1] == ("N22", "North 22 (3.5 km N)")


async def test_trip_already_configured(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the same trip can't be added twice."""
    set_zone(hass, "zone.depot", DEPOT, 300)
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
        result = await _pick_origin(hass, init_url_entry, "S1")
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "destination_zone"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_ZONE: "zone.depot"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S2"}
        )
        assert result["type"] is expected
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("no_stop_scan")
async def test_trip_ends_stored_with_all_their_platforms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test a station picked near one platform stores that end's whole station.

    Its third platform has no position: it plays no part in the distance,
    but the trip gets it too.
    """
    serve_schedule(
        aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": UNLOCATED_PLATFORM_STOPS})
    )
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    set_zone(hass, "zone.depot", DEPOT, 300)
    result = await hass.config_entries.subentries.async_init(
        (url_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: PLATFORM_2[0], CONF_LONGITUDE: PLATFORM_2[1]}},
    )
    assert _options(result)[0] == ("CENTRAL", "Central Station (0.0 km)")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "CENTRAL"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_zone"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ZONE: "zone.depot"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "S2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = url_entry.subentries.values()
    assert subentry.unique_id == '[["C1","C2","C3"],["S2"]]'
    assert subentry.data[CONF_ORIGIN_STOP_IDS] == ["C1", "C2", "C3"]


async def test_not_ready_until_the_schedule_opens(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test trips can't be added before the feed is loaded and its schedule open."""
    catalog_entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (catalog_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def _pick_origin_central(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    """Pick Central Station near Main St, then list destinations near the Depot.

    Two spots, so a list made again can be told apart by where it is
    measured from.
    """
    result = await _pick_origin(hass, entry, "CENTRAL")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], DEPOT_SPOT
    )
    assert result["step_id"] == "destination_station"
    return result


async def test_ends_read_again_when_the_destination_is_picked(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test both ends are stored as the feed has them when the trip is added.

    A destination gone lists the destinations again, with an error, as
    measured from the Depot. The origin, refreshed to one platform, is
    stored with it.
    """
    result = await _pick_origin_central(hass, init_url_entry)
    with refreshed(init_url_entry, removed=("S2",), regrouped={"CENTRAL": ("C2",)}):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S2"}
        )
        assert result["step_id"] == "destination_station"
        assert result["errors"] == {"base": "station_gone"}
        assert _options(result) == [
            ("H1", "Hospital East (1.4 km SW)"),
            ("H2", "Hospital West (2.0 km SW)"),
            ("S1", "Main St (2.8 km SE)"),
        ]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "H1"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_ORIGIN_STOP_IDS] == ["C2"]
    assert subentry.data[CONF_DESTINATION_STOP_IDS] == ["H1"]
    assert subentry.unique_id == '[["C2"],["H1"]]'


async def test_origin_gone_when_the_destination_is_picked(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test an origin gone by the destination pick lists the origins again.

    As measured from Main St, where they were listed, not from the Depot,
    with an error: another origin nearby can still be picked.
    """
    result = await _pick_origin_central(hass, init_url_entry)
    with refreshed(init_url_entry, removed=("CENTRAL",)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
        assert result["step_id"] == "origin_station"
        assert result["errors"] == {"base": "origin_gone"}
        assert _options(result) == [
            ("S1", "Main St (0.0 km)"),
            ("H1", "Hospital East (2.8 km NW)"),
            ("S2", "Depot (2.8 km NW)"),
            ("H2", "Hospital West (3.5 km W)"),
        ]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "destination_location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], MAIN_ST_SPOT
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S2"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "Main St → Depot"


async def test_origin_gone_with_one_station_left(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test an origin gone with one station left aborts before origins are listed.

    A trip from the one station left would have nowhere to go.
    """
    result = await _pick_origin_central(hass, init_url_entry)
    with refreshed(init_url_entry, removed=("CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "one_station"


async def test_origins_listed_again_leave_none_out(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test origins listed again leave out no station, not even the gone origin.

    Central Station, gone at the destination pick, is back by the next
    pick; when that pick is gone too, the origins listed again offer it.
    """
    result = await _pick_origin_central(hass, init_url_entry)
    with refreshed(init_url_entry, removed=("CENTRAL",)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["errors"] == {"base": "origin_gone"}
    with refreshed(init_url_entry, removed=("S1",)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["step_id"] == "origin_station"
    assert result["errors"] == {"base": "station_gone"}
    assert _options(result) == [
        ("CENTRAL", "Central Station (0.7 km NW)"),
        ("H1", "Hospital East (2.8 km NW)"),
        ("S2", "Depot (2.8 km NW)"),
        ("H2", "Hospital West (3.5 km W)"),
    ]


async def test_every_station_gone_at_the_destination(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed refreshed to no station at all aborts as having none.

    Not as having only the origin: the origin is gone too.
    """
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    with refreshed(init_url_entry, removed=("S1", "CENTRAL", "S2", "H1", "H2")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], DEPOT_SPOT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_stations"


async def test_regrouped_ends_share_no_platform(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a refresh moving a platform of the origin to the destination.

    Both ends are read from the one refreshed feed, which has each platform
    in one station: the trip stores them as it groups them, not the
    origin's platforms as listed.
    """
    result = await _pick_origin_central(hass, init_url_entry)
    with refreshed(init_url_entry, regrouped={"CENTRAL": ("C1",), "S1": ("S1", "C2")}):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_ORIGIN_STOP_IDS] == ["C1"]
    assert subentry.data[CONF_DESTINATION_STOP_IDS] == ["S1", "C2"]


async def test_origin_gone_when_picked(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test an origin gone when picked lists the origins again, with an error."""
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], MAIN_ST_SPOT
    )
    with refreshed(init_url_entry, removed=("S1",)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["step_id"] == "origin_station"
    assert result["errors"] == {"base": "station_gone"}
    assert "S1" not in dict(_options(result))


async def test_destination_cut_to_25_without_the_origin_among_them(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url_entry: MockConfigEntry
) -> None:
    """Test 25 destinations are listed when the origin isn't among the 26 nearest.

    Main St is the farthest of the 30 stations from where the destinations
    are listed, so none is left out in its place.
    """
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stops.txt": MANY_STOPS}))
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await _pick_origin(hass, url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_LOCATION: {CONF_LATITUDE: 41.1, CONF_LONGITUDE: -87.0}}
    )
    options = _options(result)
    assert len(options) == 25
    assert options[0] == ("N25", "North 25 (7.1 km S)")
