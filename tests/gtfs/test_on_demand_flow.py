"""Tests for adding and reconfiguring GTFS on-demand service."""

import json
from types import MappingProxyType

from pytest_homeassistant.common import (
    MockConfigEntry,
    get_fixture_path,
    get_schema_suggested_value,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import (
    SOURCE_USER,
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
    STATE_NOT_HOME,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gtfs.const import (
    CONF_ROUTE_IDS,
    SUBENTRY_TYPE_ON_DEMAND,
)

from . import (
    HOSPITAL,
    MAIN_ST,
    STATIC_URL,
    add_subentry,
    gtfs_zip,
    serve_schedule,
    set_zone,
    setup_feed,
    url_feed,
)

# Only the deviated route picks up in the town around Main St: Dial-a-Ride
# only drops off there. Both pick up at the hospital.
TOWN_ROUTES = [("DEV", "1 Deviated Line")]
HOSPITAL_ROUTES = [("DEV", "1 Deviated Line"), ("ZONE", "Dial-a-Ride")]


def _options(result: dict) -> list[tuple[str, str]]:
    """Return the routes offered, as (value, label) pairs."""
    selector = result["data_schema"].schema[CONF_ROUTE_IDS]
    return [(option["value"], option["label"]) for option in selector.config["options"]]


async def _start(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict:
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ON_DEMAND), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["tracker", "location"]
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_add_on_demand_on_the_map(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test on-demand service in a named map circle, narrowed to a route.

    Only routes picking up in it are offered: not Dial-a-Ride, which only
    drops off there.
    """
    result = await _start(hass, init_url_entry, "location")
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == {
        CONF_LATITUDE: 40.7,
        CONF_LONGITUDE: -74.0,
        CONF_RADIUS: 1000,
    }
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Downtown",
            CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]},
        },
    )
    assert result["step_id"] == "routes"
    assert _options(result) == TOWN_ROUTES

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "Downtown"
    assert subentry.unique_id == '["41.00000,-87.00000,1000",["DEV"]]'
    assert subentry.data == {
        CONF_LATITUDE: MAIN_ST[0],
        CONF_LONGITUDE: MAIN_ST[1],
        CONF_RADIUS: 1000,
        CONF_ROUTE_IDS: ["DEV"],
    }


async def test_add_on_demand_following_a_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test on-demand service around a zone's center, with the radius picked."""
    set_zone(hass, "zone.town", MAIN_ST, 10)
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500}
    )
    assert result["step_id"] == "routes"
    assert _options(result) == TOWN_ROUTES
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "town (500 m)"
    assert subentry.unique_id == '["zone.town,500",[]]'
    assert subentry.data == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: [],
    }


async def test_add_on_demand_following_a_tracker(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test on-demand service around a tracker, from the routes near it now."""
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: HOSPITAL[0],
            EntityStateAttribute.LONGITUDE: HOSPITAL[1],
        },
    )
    result = await _start(hass, init_url_entry, "tracker")
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_RADIUS) == 1000
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}
    )
    assert _options(result) == HOSPITAL_ROUTES
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["ZONE"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.title == "alex (500 m)"
    assert subentry.unique_id == '["person.alex,500",["ZONE"]]'
    assert subentry.data == {
        CONF_ENTITY_ID: "person.alex",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: ["ZONE"],
    }


async def test_tracker_away_from_service_is_accepted(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a person with no position, or none near service, follows every route.

    It moves: service may be where it goes.
    """
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [subentry] = init_url_entry.subentries.values()
    assert subentry.data == {
        CONF_ENTITY_ID: "person.alex",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: [],
    }


async def test_no_on_demand_in_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a map circle without on-demand service asks again."""
    result = await _start(hass, init_url_entry, "location")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Home",
            CONF_LOCATION: {
                CONF_LATITUDE: 40.7,
                CONF_LONGITUDE: -74.0,
                CONF_RADIUS: 100,
            },
        },
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}


async def test_zone_without_on_demand_asks_again(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone without service picking up within the radius asks again.

    A zone stays put, unlike a person or device tracker, which is taken
    away from service.
    """
    set_zone(hass, "zone.home", (40.7, -74.0), 100)
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.home", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}
    assert not init_url_entry.subentries


async def test_small_zone_with_service_within_the_radius(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a small zone is taken with service within the radius picked.

    The town is 300 m from the zone's center: outside the zone, inside the
    radius.
    """
    set_zone(hass, "zone.farm", (40.9873, -87.0), 10)
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.farm", CONF_RADIUS: 500}
    )
    assert result["step_id"] == "routes"
    assert _options(result) == TOWN_ROUTES


async def test_large_zone_without_service_within_the_radius(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a large zone is refused without service within the radius picked.

    The town, 1.1 km from the zone's center, is inside the zone but not the
    radius.
    """
    set_zone(hass, "zone.county", (40.98, -87.0), 5000)
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.county", CONF_RADIUS: 100}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_on_demand_in_zone"}
    assert not init_url_entry.subentries


async def test_zone_without_a_position_asks_again(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone without a position now asks again: it won't get one by moving."""
    hass.states.async_set("zone.nowhere", "0", {ZoneEntityStateAttribute.RADIUS: 100})
    result = await _start(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.nowhere", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    assert result["errors"] == {CONF_ENTITY_ID: "zone_unplaceable"}
    assert not init_url_entry.subentries


async def test_no_pickup_in_zone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service that only drops off in a circle is no service there.

    Here the deviated route doesn't pick up in town either: adding service
    around Main St asks again, and service following a zone there with no
    route stored has nothing to pick.
    """
    stop_times = (
        get_fixture_path("gtfs/flex/stop_times.txt", DOMAIN)
        .read_text()
        .replace(
            "DEV1,,,,TOWN,,08:05:00,08:25:00,2,2,2,",
            "DEV1,,,,TOWN,,08:05:00,08:25:00,2,1,2,",
        )
    )
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stop_times.txt": stop_times}))
    set_zone(hass, "zone.town", MAIN_ST, 500)
    entry = url_feed(
        ConfigSubentryDataWithId(
            data={CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: []},
            subentry_id="town",
            subentry_type=SUBENTRY_TYPE_ON_DEMAND,
            title="town",
            unique_id='["zone.town,500",[]]',
        )
    )
    await setup_feed(hass, entry)
    result = await _start(hass, entry, "location")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Town",
            CONF_LOCATION: {
                CONF_LATITUDE: MAIN_ST[0],
                CONF_LONGITUDE: MAIN_ST[1],
                CONF_RADIUS: 500,
            },
        },
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}

    result = await entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_on_demand_in_zone"


async def test_on_demand_already_configured(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the same zone and radius with the same routes can't be added twice."""
    set_zone(hass, "zone.town", MAIN_ST, 500)
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
        result = await _start(hass, init_url_entry, "tracker")
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {}
        )
        assert result["type"] is expected
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "already_configured"


async def test_reconfigure_on_demand(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test reconfiguring asks for the routes again, as they are."""
    set_zone(hass, "zone.town", HOSPITAL, 500)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="town",
        unique_id='["zone.town,500",["DEV"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["step_id"] == "routes"
    assert _options(result) == HOSPITAL_ROUTES
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_ROUTE_IDS) == [
        "DEV"
    ]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["ZONE"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = init_url_entry.subentries["town"]
    assert subentry.unique_id == '["zone.town,500",["ZONE"]]'
    assert subentry.data == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: ["ZONE"],
    }


async def test_reconfigure_keeps_a_route_only_dropping_off(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a stored route that only drops off in the circle stays offered.

    Dial-a-Ride only drops off in town, where the deviated route picks up:
    both are offered, the stored one picked.
    """
    set_zone(hass, "zone.town", MAIN_ST, 500)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: ["ZONE"]},
        subentry_id="town",
        title="town",
        unique_id='["zone.town,500",["ZONE"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["step_id"] == "routes"
    assert _options(result) == HOSPITAL_ROUTES
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_ROUTE_IDS) == [
        "ZONE"
    ]


async def test_reconfigure_away_from_service(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a tracker away from service keeps its routes offered.

    Routes no longer in the schedule are offered by id.
    """
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {EntityStateAttribute.LATITUDE: 40.7, EntityStateAttribute.LONGITUDE: -74.0},
    )
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {
            CONF_ENTITY_ID: "person.alex",
            CONF_RADIUS: 500,
            CONF_ROUTE_IDS: ["DEV", "GONE"],
        },
        subentry_id="alex",
        title="alex (500 m)",
        unique_id='["person.alex,500",["DEV","GONE"]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    assert result["step_id"] == "routes"
    assert _options(result) == [("DEV", "1 Deviated Line"), ("GONE", "GONE")]
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_ROUTE_IDS) == [
        "DEV",
        "GONE",
    ]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["alex"].data[CONF_ROUTE_IDS] == ["DEV"]


async def test_reconfigure_moved_zone(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test service following a zone moved away from its routes still offers them."""
    set_zone(hass, "zone.town", HOSPITAL, 300)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 300, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="town",
        unique_id='["zone.town,300",["DEV"]]',
    )
    set_zone(hass, "zone.town", (40.7, -74.0), 300)
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["step_id"] == "routes"
    assert _options(result) == [("DEV", "1 Deviated Line")]


async def test_reconfigure_nothing_to_pick(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test routes can't be picked with no service near and none kept."""
    set_zone(hass, "zone.town", (40.7, -74.0), 300)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 300, CONF_ROUTE_IDS: []},
        subentry_id="town",
        title="town",
        unique_id='["zone.town,300",[]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_on_demand_in_zone"


async def _add_unplaceable(
    hass: HomeAssistant, entry: MockConfigEntry, routes: list[str]
) -> None:
    """Add a tracker without a position and a deleted zone, storing the routes."""
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    stored = json.dumps(routes, separators=(",", ":"))
    await add_subentry(
        hass,
        entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500, CONF_ROUTE_IDS: routes},
        subentry_id="alex",
        title="alex (500 m)",
        unique_id=f'["person.alex,500",{stored}]',
    )
    await add_subentry(
        hass,
        entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.gone", CONF_RADIUS: 500, CONF_ROUTE_IDS: routes},
        subentry_id="gone",
        title="gone",
        unique_id=f'["zone.gone,500",{stored}]',
    )


async def test_reconfigure_circle_unavailable(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone or tracker that can't be placed, with no route stored.

    A deleted zone, or a tracker without a position, says so: not that
    there is no on-demand service.
    """
    await _add_unplaceable(hass, init_url_entry, [])
    for subentry_id in ("alex", "gone"):
        result = await init_url_entry.start_subentry_reconfigure_flow(hass, subentry_id)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "circle_unavailable"


async def test_reconfigure_unplaced_keeps_the_stored_routes(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a zone or tracker that can't be placed offers its stored routes.

    They are offered alone and picked, so saving unchanged keeps them.
    """
    await _add_unplaceable(hass, init_url_entry, ["DEV"])
    for subentry_id in ("alex", "gone"):
        result = await init_url_entry.start_subentry_reconfigure_flow(hass, subentry_id)
        assert result["step_id"] == "routes"
        assert _options(result) == [("DEV", "1 Deviated Line")]
        schema = result["data_schema"].schema
        assert get_schema_suggested_value(schema, CONF_ROUTE_IDS) == ["DEV"]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
        )
        assert result["reason"] == "reconfigure_successful"
        assert init_url_entry.subentries[subentry_id].data[CONF_ROUTE_IDS] == ["DEV"]


async def test_feed_closed_during_the_flow(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed a reload closes under the flow's reads aborts as not ready."""
    result = await _start(hass, init_url_entry, "location")
    init_url_entry.runtime_data.static.data.close()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Downtown",
            CONF_LOCATION: {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1]},
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_feed_closed_before_reconfiguring(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a feed a reload closed aborts a route change as not ready."""
    set_zone(hass, "zone.town", MAIN_ST, 500)
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="town",
        unique_id='["zone.town,500",["DEV"]]',
    )
    init_url_entry.runtime_data.static.data.close()
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_not_ready_until_the_schedule_opens(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test service can't be added or changed before the schedule opens."""
    set_zone(hass, "zone.town", MAIN_ST, 500)
    catalog_entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        catalog_entry,
        ConfigSubentry(
            data=MappingProxyType(
                {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: []}
            ),
            subentry_id="town",
            subentry_type=SUBENTRY_TYPE_ON_DEMAND,
            title="town",
            unique_id='["zone.town,500",[]]',
        ),
    )
    result = await hass.config_entries.subentries.async_init(
        (catalog_entry.entry_id, SUBENTRY_TYPE_ON_DEMAND),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"
    result = await catalog_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_reconfigure_to_another_services_routes(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test routes another service of the same zone has can't be picked."""
    set_zone(hass, "zone.town", MAIN_ST, 500)
    for subentry_id, route_ids in (("dev", ["DEV"]), ("zone", ["ZONE"])):
        await add_subentry(
            hass,
            init_url_entry,
            SUBENTRY_TYPE_ON_DEMAND,
            {CONF_ENTITY_ID: "zone.town", CONF_RADIUS: 500, CONF_ROUTE_IDS: route_ids},
            subentry_id=subentry_id,
            title="town",
            unique_id=f'["zone.town,500",["{route_ids[0]}"]]',
        )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "zone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert init_url_entry.subentries["zone"].data[CONF_ROUTE_IDS] == ["ZONE"]
