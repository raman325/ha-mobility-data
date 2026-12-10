"""Tests for adding and reconfiguring GTFS on-demand service."""

import json
from types import MappingProxyType
from unittest.mock import patch

from pytest_homeassistant.common import (
    MockConfigEntry,
    get_fixture_path,
    get_schema_suggested_value,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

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
    CONF_ZONE,
    STATE_NOT_HOME,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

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
    setup_feed,
    url_feed,
)

# Only the deviated route picks up in the town around Main St: Dial-a-Ride
# only drops off there. Both pick up at the hospital.
TOWN_ROUTES = [("DEV", "1 Deviated Line")]
HOSPITAL_ROUTES = [("DEV", "1 Deviated Line"), ("ZONE", "Dial-a-Ride")]
# Map circles around Main St (in town), the hospital, and away from service.
TOWN = {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1], CONF_RADIUS: 500}
TOWN_ID = "41.00000,-87.00000,500"
AT_HOSPITAL = {
    CONF_LATITUDE: HOSPITAL[0],
    CONF_LONGITUDE: HOSPITAL[1],
    CONF_RADIUS: 500,
}
AT_HOSPITAL_ID = "41.01000,-87.03500,500"
AWAY = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 300}
AWAY_ID = "40.70000,-74.00000,300"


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
    """Test a tracker with no position, or none near service, follows every route.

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


async def test_no_on_demand_here(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a map circle without on-demand service asks again."""
    result = await _start(hass, init_url_entry, "location")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Home", CONF_LOCATION: AWAY}
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}


async def test_no_pickup_here(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service that only drops off in a circle is no service there.

    Here the deviated route doesn't pick up in town either: adding service
    around Main St asks again, and service there with no route stored has
    nothing to pick.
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
    entry = url_feed(
        ConfigSubentryDataWithId(
            data={**TOWN, CONF_ROUTE_IDS: []},
            subentry_id="town",
            subentry_type=SUBENTRY_TYPE_ON_DEMAND,
            title="Town",
            unique_id=f'["{TOWN_ID}",[]]',
        )
    )
    await setup_feed(hass, entry)
    result = await _start(hass, entry, "location")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Town", CONF_LOCATION: TOWN}
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}

    result = await entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_on_demand_in_zone"


async def test_on_demand_already_configured(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test the same circle with the same routes can't be added twice."""
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
        result = await _start(hass, init_url_entry, "location")
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_NAME: "Town", CONF_LOCATION: TOWN}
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
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {**AT_HOSPITAL, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="Hospital",
        unique_id=f'["{AT_HOSPITAL_ID}",["DEV"]]',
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
    assert subentry.title == "Hospital"
    assert subentry.unique_id == f'["{AT_HOSPITAL_ID}",["ZONE"]]'
    assert subentry.data == {**AT_HOSPITAL, CONF_ROUTE_IDS: ["ZONE"]}


async def test_reconfigure_keeps_a_route_only_dropping_off(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a stored route that only drops off in the circle stays offered.

    Dial-a-Ride only drops off in town, where the deviated route picks up:
    both are offered, the stored one picked.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {**TOWN, CONF_ROUTE_IDS: ["ZONE"]},
        subentry_id="town",
        title="Town",
        unique_id=f'["{TOWN_ID}",["ZONE"]]',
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


async def test_reconfigure_nothing_to_pick(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test routes can't be picked with no service near and none kept."""
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {**AWAY, CONF_ROUTE_IDS: []},
        subentry_id="away",
        title="Away",
        unique_id=f'["{AWAY_ID}",[]]',
    )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "away")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_on_demand_in_zone"


async def _add_unplaceable(
    hass: HomeAssistant, entry: MockConfigEntry, routes: list[str]
) -> None:
    """Add service around a tracker without a position, storing the routes."""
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


async def test_reconfigure_circle_unavailable(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a tracker that can't be placed, with no route stored.

    A tracker without a position says so: not that there is no on-demand
    service.
    """
    await _add_unplaceable(hass, init_url_entry, [])
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "circle_unavailable"


async def test_reconfigure_unplaceable_keeps_the_stored_routes(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a tracker that can't be placed offers its stored routes.

    They are offered alone and picked, so saving unchanged keeps them.
    """
    await _add_unplaceable(hass, init_url_entry, ["DEV"])
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "alex")
    assert result["step_id"] == "routes"
    assert _options(result) == [("DEV", "1 Deviated Line")]
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ROUTE_IDS) == ["DEV"]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["reason"] == "reconfigure_successful"
    subentry = init_url_entry.subentries["alex"]
    assert subentry.title == "alex (500 m)"
    assert subentry.data[CONF_ROUTE_IDS] == ["DEV"]


# Service that followed a zone, gone when zone circles became map circles,
# narrowed to Dial-a-Ride.
UNPLACED = {CONF_ZONE: "zone.gone", CONF_ROUTE_IDS: ["ZONE"]}


async def _replace(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict:
    """Add unplaced service, then reconfigure it, picking how to place it again."""
    await add_subentry(
        hass,
        entry,
        SUBENTRY_TYPE_ON_DEMAND,
        UNPLACED,
        subentry_id="gone",
        title="Gone",
        unique_id='["zone.gone",["ZONE"]]',
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "gone")
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "replace"
    assert result["menu_options"] == ["tracker", "location"]
    assert result["description_placeholders"] == {"name": "Gone", "zone": "zone.gone"}
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_place_unplaced_on_the_map(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test unplaced service is placed on the map, keeping its routes.

    A circle without service asks again, stored routes or not. In town, the
    stored route (only dropping off there) is offered beside those picking
    up, and picked. The service takes the new circle's title and unique
    ID, without the zone, and its issue goes away.
    """
    result = await _replace(hass, init_url_entry, "location")
    issue_id = f"zone_circle_{init_url_entry.entry_id}_gone"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert result["step_id"] == "location"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Away", CONF_LOCATION: AWAY}
    )
    assert result["step_id"] == "location"
    assert result["errors"] == {"base": "no_on_demand_in_zone"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Town", CONF_LOCATION: TOWN}
    )
    assert result["step_id"] == "routes"
    assert _options(result) == HOSPITAL_ROUTES
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_ROUTE_IDS) == [
        "ZONE"
    ]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["ZONE"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    subentry = init_url_entry.subentries["gone"]
    assert subentry.title == "Town"
    assert subentry.data == {**TOWN, CONF_ROUTE_IDS: ["ZONE"]}
    assert subentry.unique_id == f'["{TOWN_ID}",["ZONE"]]'
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_place_unplaced_by_a_tracker_away_from_service(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test unplaced service placed by a tracker away from service keeps its routes.

    There's nothing to offer but what's stored, so it's kept without asking:
    never widened to every route.
    """
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    result = await _replace(hass, init_url_entry, "tracker")
    assert result["step_id"] == "tracker"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = init_url_entry.subentries["gone"]
    assert subentry.title == "alex (500 m)"
    assert subentry.data == {
        CONF_ENTITY_ID: "person.alex",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: ["ZONE"],
    }
    assert subentry.unique_id == '["person.alex,500",["ZONE"]]'


async def test_place_unplaced_by_a_tracker_near_service(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test a tracker near service offers its routes and the stored ones, picked."""
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: MAIN_ST[0],
            EntityStateAttribute.LONGITUDE: MAIN_ST[1],
        },
    )
    result = await _replace(hass, init_url_entry, "tracker")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}
    )
    assert result["step_id"] == "routes"
    assert _options(result) == HOSPITAL_ROUTES
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_ROUTE_IDS) == [
        "ZONE"
    ]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["ZONE"]}
    )
    assert result["reason"] == "reconfigure_successful"
    assert init_url_entry.subentries["gone"].data[CONF_ROUTE_IDS] == ["ZONE"]


async def test_placing_unplaced_deletes_its_issue_at_once(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test saving re-placed service deletes its issue, without the reload."""
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    result = await _replace(hass, init_url_entry, "tracker")
    issue_id = f"zone_circle_{init_url_entry.entry_id}_gone"
    with patch.object(hass.config_entries, "async_reload") as reload:
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    reload.assert_called_once_with(init_url_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_place_unplaced_onto_another(
    hass: HomeAssistant,
    init_url_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test unplaced service can't be placed as other service already is.

    It stays unplaced, with its issue.
    """
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {**TOWN, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="Town",
        unique_id=f'["{TOWN_ID}",["DEV"]]',
    )
    result = await _replace(hass, init_url_entry, "location")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Town", CONF_LOCATION: TOWN}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert init_url_entry.subentries["gone"].data == UNPLACED
    issue_id = f"zone_circle_{init_url_entry.entry_id}_gone"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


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
    await add_subentry(
        hass,
        init_url_entry,
        SUBENTRY_TYPE_ON_DEMAND,
        {**TOWN, CONF_ROUTE_IDS: ["DEV"]},
        subentry_id="town",
        title="Town",
        unique_id=f'["{TOWN_ID}",["DEV"]]',
    )
    init_url_entry.runtime_data.static.data.close()
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "town")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"


async def test_not_ready_until_the_schedule_opens(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test service can't be added, changed or placed again before the schedule opens."""
    catalog_entry.add_to_hass(hass)
    for subentry_id, data in (("town", TOWN), ("gone", {CONF_ZONE: "zone.gone"})):
        hass.config_entries.async_add_subentry(
            catalog_entry,
            ConfigSubentry(
                data=MappingProxyType({**data, CONF_ROUTE_IDS: []}),
                subentry_id=subentry_id,
                subentry_type=SUBENTRY_TYPE_ON_DEMAND,
                title=subentry_id,
                unique_id=subentry_id,
            ),
        )
    result = await hass.config_entries.subentries.async_init(
        (catalog_entry.entry_id, SUBENTRY_TYPE_ON_DEMAND),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ready"
    for subentry_id in ("town", "gone"):
        result = await catalog_entry.start_subentry_reconfigure_flow(hass, subentry_id)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "not_ready"


async def test_reconfigure_to_another_services_routes(
    hass: HomeAssistant, init_url_entry: MockConfigEntry
) -> None:
    """Test routes another service of the same circle has can't be picked."""
    for subentry_id, route_ids in (("dev", ["DEV"]), ("zone", ["ZONE"])):
        await add_subentry(
            hass,
            init_url_entry,
            SUBENTRY_TYPE_ON_DEMAND,
            {**TOWN, CONF_ROUTE_IDS: route_ids},
            subentry_id=subentry_id,
            title="Town",
            unique_id=f'["{TOWN_ID}",["{route_ids[0]}"]]',
        )
    result = await init_url_entry.start_subentry_reconfigure_flow(hass, "zone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ROUTE_IDS: ["DEV"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert init_url_entry.subentries["zone"].data[CONF_ROUTE_IDS] == ["ZONE"]
