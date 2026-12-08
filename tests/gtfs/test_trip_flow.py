"""Tests for adding GTFS trips."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
)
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

from . import CENTRAL, DEPOT, MAIN_ST, PLATFORM_2, set_zone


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


async def test_same_station(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a trip can't end at the station it starts from.

    The origin isn't listed as a destination, and a circle holding only the
    origin is asked for again.
    """
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_LOCATION: {
                CONF_LATITUDE: MAIN_ST[0],
                CONF_LONGITUDE: MAIN_ST[1],
                CONF_RADIUS: 10,
            }
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "destination_location"
    assert result["errors"] == {"base": "same_station"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]}},
    )
    assert result["step_id"] == "destination_station"
    selector = result["data_schema"].schema[CONF_STATION_ID]
    assert [option["value"] for option in selector.config["options"]] == ["CENTRAL"]


async def test_no_stops_at_the_destination(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a destination circle without stations asks again."""
    result = await _pick_origin(hass, init_url_entry, "S1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "destination_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_LOCATION: {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0}}
    )
    assert result["step_id"] == "destination_location"
    assert result["errors"] == {"base": "no_stops_in_zone"}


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
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a circle around one platform stores that end's whole station."""
    set_zone(hass, "zone.depot", DEPOT, 300)
    result = await hass.config_entries.subentries.async_init(
        (init_url_entry.entry_id, SUBENTRY_TYPE_TRIP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "origin_location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_LOCATION: {
                CONF_LATITUDE: PLATFORM_2[0],
                CONF_LONGITUDE: PLATFORM_2[1],
                CONF_RADIUS: 10,
            }
        },
    )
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
    [subentry] = init_url_entry.subentries.values()
    assert subentry.unique_id == '[["C1","C2"],["S2"]]'
    assert subentry.data[CONF_ORIGIN_STOP_IDS] == ["C1", "C2"]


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
