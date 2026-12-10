"""Tests for adding and reconfiguring GTFS nearby boards."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_RADIUS,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from custom_components.mobility_data.gtfs.const import (
    CONF_MAX_STATIONS,
    SUBENTRY_TYPE_NEARBY,
)
from tests.gbfs import HOME_AREA, area_subentry, mock_feed, setup_dockless

from . import MAIN_ST, add_subentry, set_zone

ALEX_POSITION = {
    EntityStateAttribute.LATITUDE: MAIN_ST[0],
    EntityStateAttribute.LONGITUDE: MAIN_ST[1],
}


async def _start(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_NEARBY), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    return result


async def _add_alex(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add a board of the 5 stations within 500 m of Alex."""
    await add_subentry(
        hass,
        entry,
        SUBENTRY_TYPE_NEARBY,
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
        subentry_id="alex",
        title="alex nearby (500 m)",
        unique_id="person.alex,500,5",
    )


async def test_add_nearby(hass: HomeAssistant, init_url_entry: MockConfigEntry) -> None:
    """Test a board following a person, with its radius and station cap."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    result = await _start(hass, init_url_entry)
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_RADIUS) == 500
    assert get_schema_suggested_value(schema, CONF_MAX_STATIONS) == 5
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 800, CONF_MAX_STATIONS: 3},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_TYPE_NEARBY
    assert subentry.title == "alex nearby (800 m)"
    assert subentry.unique_id == "person.alex,800,3"
    assert subentry.data == {
        CONF_ENTITY_ID: "person.alex",
        CONF_RADIUS: 800,
        CONF_MAX_STATIONS: 3,
    }
    assert isinstance(subentry.data[CONF_MAX_STATIONS], int)


async def test_add_nearby_following_a_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board following a zone, with the radius picked, not the zone's."""
    set_zone(hass, "zone.town", MAIN_ST, 10)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 800, CONF_MAX_STATIONS: 3},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "town nearby (800 m)"
    assert subentry.unique_id == "zone.town,800,3"
    assert subentry.data == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: 800,
        CONF_MAX_STATIONS: 3,
    }


async def test_add_nearby_zone_without_a_station(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone without a station within the radius asks again.

    Neither the zone nor the stations move, so the board would show
    nothing. A person there is taken: they move.
    """
    set_zone(hass, "zone.home", (40.7, -74.0), 10)
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {EntityStateAttribute.LATITUDE: 40.7, EntityStateAttribute.LONGITUDE: -74.0},
    )
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.home", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    assert result["errors"] == {"base": "no_stops_in_zone"}
    assert not init_url_entry.subentries

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_add_nearby_small_zone_with_a_station_within_the_radius(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a small zone is taken with a station within the radius picked.

    Main St is 300 m from the zone's center: outside the zone, inside the
    radius.
    """
    set_zone(hass, "zone.corner", (40.9973, -87.0), 10)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.corner", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_url_entry.subentries


async def test_add_nearby_large_zone_without_a_station_within_the_radius(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a large zone is refused without a station within the radius picked.

    Main St, 2.2 km from the zone's center, is inside the zone but not the
    radius.
    """
    set_zone(hass, "zone.county", (40.98, -87.0), 5000)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.county", CONF_RADIUS: 100, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_stops_in_zone"}
    assert not init_url_entry.subentries


@pytest.mark.parametrize("state", [STATE_UNKNOWN, STATE_UNAVAILABLE])
async def test_add_nearby_zone_unknown_or_unavailable(
    hass: HomeAssistant, init_url_entry: MockConfigEntry, state: str
) -> None:
    """Test a zone that is unknown or unavailable can't be placed, position or not.

    As a tracker in either state places nothing, neither does a zone.
    """
    hass.states.async_set(
        "zone.town",
        state,
        {
            EntityStateAttribute.LATITUDE: MAIN_ST[0],
            EntityStateAttribute.LONGITUDE: MAIN_ST[1],
            ZoneEntityStateAttribute.RADIUS: 100,
        },
    )
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "zone_unplaceable"}
    assert not init_url_entry.subentries


async def test_add_nearby_zone_without_a_position(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone without a position is refused: it won't get one by moving."""
    hass.states.async_set("zone.nowhere", "0", {ZoneEntityStateAttribute.RADIUS: 100})
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.nowhere", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "zone_unplaceable"}
    assert not init_url_entry.subentries


async def test_reconfigure_nearby_to_a_zone_without_a_station(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board can't move to a zone without a station within the radius."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    set_zone(hass, "zone.home", (40.7, -74.0), 10)
    await _add_alex(hass, init_url_entry)
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "zone.home", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    assert result["errors"] == {"base": "no_stops_in_zone"}
    assert init_url_entry.subentries["alex"].data[CONF_ENTITY_ID] == "person.alex"


async def test_add_nearby_following_a_closest_vehicle_tracker(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a board is offered a bike & scooter area's closest-vehicle tracker.

    Only areas leave those out: a board places no vehicles, so whatever it
    follows can't be placed by it in turn.
    """
    mock_feed(aioclient_mock, "v3_dockless")
    await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    closest = "device_tracker.near_home_closest_vehicle"
    assert hass.states.get(closest) is not None
    result = await _start(hass, init_url_entry)
    (config,) = (
        value.config
        for key, value in result["data_schema"].schema.items()
        if key == CONF_ENTITY_ID
    )
    assert "exclude_entities" not in config
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: closest, CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_add_nearby_without_a_position(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a tracker without a position now is taken: it may get one later.

    The title rounds the radius, as the unique ID does.
    """
    hass.states.async_set("device_tracker.phone", STATE_UNKNOWN)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_ENTITY_ID: "device_tracker.phone",
            CONF_RADIUS: 250.4,
            CONF_MAX_STATIONS: 20,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "phone nearby (250 m)"
    assert subentry.unique_id == "device_tracker.phone,250,20"


async def test_add_nearby_with_a_missing_tracker(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test an entity that doesn't exist is refused."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.gone", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "entity_not_found"}


async def test_add_nearby_with_a_bad_radius(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a radius that isn't a number above 0 is refused."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_ENTITY_ID: "person.alex",
            CONF_RADIUS: float("nan"),
            CONF_MAX_STATIONS: 5,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_RADIUS: "invalid_radius"}


@pytest.mark.parametrize("cap", [2.5, float("nan")])
async def test_add_nearby_with_a_fractional_cap(
    hass: HomeAssistant, init_url_entry: MockConfigEntry, cap: float
) -> None:
    """Test a station cap that isn't a whole number is refused.

    The number selector checks only its range, which NaN passes.
    """
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: cap},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_MAX_STATIONS: "invalid_station_cap"}


async def test_add_nearby_errors_together(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a fractional cap is refused in the same submit as the other fields."""
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_ENTITY_ID: "person.gone",
            CONF_RADIUS: float("nan"),
            CONF_MAX_STATIONS: 2.5,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_ENTITY_ID: "entity_not_found",
        CONF_RADIUS: "invalid_radius",
        CONF_MAX_STATIONS: "invalid_station_cap",
    }


@pytest.mark.parametrize(("radius", "cap"), [(0, 5), (100001, 5), (500, 0), (500, 21)])
async def test_add_nearby_out_of_range(
    hass: HomeAssistant, init_url_entry: MockConfigEntry, radius: float, cap: float
) -> None:
    """Test a radius outside 1 to 100000 m or a cap outside 1 to 20 is refused."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    result = await _start(hass, init_url_entry)
    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_ENTITY_ID: "person.alex",
                CONF_RADIUS: radius,
                CONF_MAX_STATIONS: cap,
            },
        )


async def test_add_nearby_already_configured(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board of the same tracker, rounded radius and cap is refused."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    await _add_alex(hass, init_url_entry)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.3, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_add_nearby_with_another_cap(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the same tracker and radius with another cap is another board."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    await _add_alex(hass, init_url_entry)
    result = await _start(hass, init_url_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 2},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {subentry.unique_id for subentry in init_url_entry.subentries.values()} == {
        "person.alex,500,5",
        "person.alex,500,2",
    }


async def test_add_nearby_before_the_feed_opens(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test a board can't be added until the feed is open."""
    catalog_entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (catalog_entry.entry_id, SUBENTRY_TYPE_NEARBY),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_reconfigure_nearby(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a board moves to another tracker, radius and cap."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    hass.states.async_set("person.sam", STATE_UNKNOWN)
    await _add_alex(hass, init_url_entry)
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ENTITY_ID) == "person.alex"
    assert get_schema_suggested_value(schema, CONF_RADIUS) == 500
    assert get_schema_suggested_value(schema, CONF_MAX_STATIONS) == 5
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.sam", CONF_RADIUS: 1200, CONF_MAX_STATIONS: 8},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = init_url_entry.subentries["alex"]
    assert subentry.title == "sam nearby (1200 m)"
    assert subentry.unique_id == "person.sam,1200,8"
    assert subentry.data == {
        CONF_ENTITY_ID: "person.sam",
        CONF_RADIUS: 1200,
        CONF_MAX_STATIONS: 8,
    }


async def test_reconfigure_nearby_errors(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a reconfigure refuses what adding does."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    await _add_alex(hass, init_url_entry)
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.gone", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["errors"] == {CONF_ENTITY_ID: "entity_not_found"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 1.5},
    )
    assert result["errors"] == {CONF_MAX_STATIONS: "invalid_station_cap"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_ENTITY_ID: "person.gone",
            CONF_RADIUS: float("nan"),
            CONF_MAX_STATIONS: 1.5,
        },
    )
    assert result["errors"] == {
        CONF_ENTITY_ID: "entity_not_found",
        CONF_RADIUS: "invalid_radius",
        CONF_MAX_STATIONS: "invalid_station_cap",
    }


async def test_reconfigure_nearby_onto_another_board(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test moving onto another board's tracker, radius and cap is refused."""
    hass.states.async_set("person.alex", STATE_NOT_HOME, ALEX_POSITION)
    await _add_alex(hass, init_url_entry)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_NEARBY,
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 2},
        subentry_id="alex_two",
        title="alex nearby (500 m)",
        unique_id="person.alex,500,2",
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex_two")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_MAX_STATIONS: 5},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert init_url_entry.subentries["alex_two"].data[CONF_MAX_STATIONS] == 2
