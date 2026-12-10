"""Tests for adding GTFS trips."""

from unittest.mock import patch

from aiomobilitydatabase.feeds import TransitFeedHandle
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
    refreshed_without,
    serve_schedule,
    set_zone,
)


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


async def test_no_destination_besides_the_origin(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed with no other station with a position aborts at the destination."""
    stations_nearest = TransitFeedHandle.stations_nearest
    with patch.object(
        TransitFeedHandle,
        "stations_nearest",
        autospec=True,
        side_effect=lambda handle, latitude, longitude, limit: [
            item
            for item in stations_nearest(handle, latitude, longitude, limit=limit)
            if item.station.id == "S1"
        ],
    ):
        result = await hass.config_entries.subentries.async_init(
            (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP),
            context={"source": SOURCE_USER},
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "origin_location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
        )
        assert _options(result) == [("S1", "Main St (0.0 km)")]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "same_station"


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


async def test_stations_read_again_when_picked(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test each end picked is read again from the feed, which may have refreshed.

    One gone lists the stations again from the same spot, with an error;
    one still there is stored with the platforms it has now.
    """
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    main_st = {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], main_st
    )
    with refreshed_without(init_url_entry, "S1"):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S1"}
        )
        assert result["step_id"] == "origin_station"
        assert result["errors"] == {"base": "station_gone"}
        assert "S1" not in dict(_options(result))
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "CENTRAL"}
        )
        assert result["step_id"] == "destination"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "destination_location"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], main_st
        )
    with refreshed_without(init_url_entry, "S1", "S2"):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "S2"}
        )
        assert result["step_id"] == "destination_station"
        assert result["errors"] == {"base": "station_gone"}
        assert _options(result) == [
            ("H1", "Hospital East (2.8 km NW)"),
            ("H2", "Hospital West (3.5 km W)"),
        ]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_STATION_ID: "H1"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data[CONF_ORIGIN_STOP_IDS] == ["C2"]
    assert subentry.data[CONF_DESTINATION_STOP_IDS] == ["H1"]
