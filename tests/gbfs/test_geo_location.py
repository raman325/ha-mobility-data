"""Tests for the GBFS map events."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    SUBENTRY_TYPE_AREA,
    UPDATE_INTERVAL,
)
from custom_components.mobility_data.gbfs.geo_location import (
    DATA_ENTITY_IDS,
    GbfsVehicleEvent,
    _EntityIds,
)

from . import BASE_URL, DOCKLESS_URL, mock_feed, serve_edited_feed

# The dockless fixture's free vehicles in HOME_AREA: sc1 at 111.2 m, sc2 at
# 333.6 m (scooters), eb1 at 337.2 m (an e-bike). sc5 is free at 40.72.
HOME_AREA = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
DOCKLESS = f"{BASE_URL}/v3_dockless"
ALEX = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    EntityStateAttribute.FRIENDLY_NAME: "Alex",
}


def _area(
    subentry_id: str, data: dict[str, Any], shown: bool | None = True
) -> ConfigSubentryDataWithId:
    """Return an area; shown None leaves the choice out, as before the map step."""
    if shown is not None:
        data = {**data, CONF_SHOW_ON_MAP: shown}
    return ConfigSubentryDataWithId(
        data=data,
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_AREA,
        title=subentry_id,
        unique_id=subentry_id,
    )


async def _setup(
    hass: HomeAssistant, *areas: ConfigSubentryDataWithId
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL},
        subentries_data=list(areas),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _distances(hass: HomeAssistant) -> list[float]:
    """Return the events' states, sorted."""
    return sorted(float(state.state) for state in hass.states.async_all("geo_location"))


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@contextmanager
def _adding_waits_once() -> Iterator[None]:
    """Have each event's add wait once, as an entity's preparation may.

    Otherwise the platform, which starts adding at once, finishes before the
    next update.
    """
    prepare = GbfsVehicleEvent.async_prepare_to_add_to_hass

    async def prepare_slowly(event: GbfsVehicleEvent) -> None:
        await asyncio.sleep(0)
        await prepare(event)

    with patch.object(GbfsVehicleEvent, "async_prepare_to_add_to_hass", prepare_slowly):
        yield


@pytest.mark.usefixtures("mock_dockless_feed")
@pytest.mark.parametrize("shown", [False, None])
async def test_no_events_without_an_area_on_the_map(
    hass: HomeAssistant, shown: bool | None
) -> None:
    """Test areas not shown on the map, or from before the choice existed, show nothing."""
    await _setup(hass, _area("home", HOME_AREA, shown))
    assert hass.states.async_all("geo_location") == []


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_events(hass: HomeAssistant) -> None:
    """Test each free vehicle in the area is an event, named after its type."""
    await _setup(hass, _area("home", HOME_AREA))
    states = {state.entity_id: state for state in hass.states.async_all("geo_location")}
    assert set(states) == {
        "geo_location.scooter",
        "geo_location.scooter_2",
        "geo_location.e_bike",
    }
    scooter = states["geo_location.scooter"]
    assert float(scooter.state) == pytest.approx(111.2, abs=0.1)
    assert scooter.attributes == {
        "source": "mobility_data",
        "latitude": 40.701,
        "longitude": -74.0,
        "unit_of_measurement": "m",
        "friendly_name": "Scooter",
        "icon": "mdi:scooter-electric",
    }
    assert float(states["geo_location.scooter_2"].state) == pytest.approx(
        333.6, abs=0.1
    )
    e_bike = states["geo_location.e_bike"]
    assert float(e_bike.state) == pytest.approx(337.2, abs=0.5)
    assert e_bike.attributes["icon"] == "mdi:bicycle-electric"


async def test_event_names(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an event takes its type's published name, else its group's, else Vehicle."""

    def rename_types(document: dict[str, Any]) -> None:
        for vehicle_type in document["data"]["vehicle_types"]:
            if vehicle_type["vehicle_type_id"] == "scooter":
                vehicle_type["name"] = [{"text": "Kick", "language": "en"}]
            else:
                del vehicle_type["name"]

    def add_untyped(document: dict[str, Any]) -> None:
        base = {"lat": 40.7, "lon": -74.0, "is_reserved": False, "is_disabled": False}
        document["data"]["vehicles"] += [
            {**base, "vehicle_id": "ghost", "vehicle_type_id": "ghost"},
            {**base, "vehicle_id": "untyped"},
        ]

    await serve_edited_feed(
        hass,
        aioclient_mock,
        {"vehicle_types": rename_types, "vehicle_status": add_untyped},
        "v3_dockless",
    )
    await _setup(hass, _area("home", HOME_AREA))
    events = sorted(
        (state.entity_id, state.name, state.attributes["icon"])
        for state in hass.states.async_all("geo_location")
    )
    # The entity IDs Home Assistant derives from the names, in feed order.
    assert events == [
        ("geo_location.e_bike", "E-bike", "mdi:bicycle-electric"),
        ("geo_location.kick", "Kick", "mdi:scooter-electric"),
        ("geo_location.kick_2", "Kick", "mdi:scooter-electric"),
        ("geo_location.vehicle", "Vehicle", "mdi:map-marker"),
        ("geo_location.vehicle_2", "Vehicle", "mdi:map-marker"),
    ]


async def test_events_follow_polls(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polls move, add and remove events, and leave unchanged ones unwritten."""
    mock_feed(aioclient_mock, "v3_dockless")
    await _setup(hass, _area("home", HOME_AREA))
    e_bike_reported = hass.states.get("geo_location.e_bike").last_reported

    def move_vehicles(document: dict[str, Any]) -> None:
        vehicles = document["data"]["vehicles"]
        for vehicle in vehicles:
            if vehicle["vehicle_id"] == "sc1":
                vehicle["lat"] = 40.7015
        vehicles[:] = [v for v in vehicles if v["vehicle_id"] != "sc2"]
        vehicles.append({**vehicles[0], "vehicle_id": "sc9", "lat": 40.7008})

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": move_vehicles}, "v3_dockless"
    )
    await _poll(hass, freezer)
    assert float(hass.states.get("geo_location.scooter").state) == pytest.approx(
        166.8, abs=0.1
    )
    assert _distances(hass) == pytest.approx([89.0, 166.8, 337.2], abs=0.5)
    assert hass.states.get("geo_location.e_bike").last_reported == e_bike_reported


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_overlapping_areas_show_each_vehicle_once(hass: HomeAssistant) -> None:
    """Test a vehicle in two areas is one event, at the nearer center's distance.

    An area not shown on the map adds nothing, even where it has vehicles.
    """
    work = {CONF_LATITUDE: 40.704, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
    far = {CONF_LATITUDE: 40.72, CONF_LONGITUDE: -74.0, CONF_RADIUS: 100}
    await _setup(
        hass,
        _area("home", HOME_AREA),
        _area("work", work),
        _area("far", far, shown=False),
    )
    assert _distances(hass) == pytest.approx([111.2, 111.2, 337.2], abs=0.5)


@pytest.mark.parametrize("document", ["vehicle_types", "vehicle_status"])
async def test_failed_poll_removes_events_until_the_next(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    document: str,
) -> None:
    """Test no event is shown while the poll, or only its vehicle fetch, fails."""
    mock_feed(aioclient_mock, "v3_dockless")
    await _setup(hass, _area("home", HOME_AREA))
    assert len(_distances(hass)) == 3

    aioclient_mock.clear_requests()
    # Registered first, so it wins over the fixture mock of the same URL.
    aioclient_mock.get(f"{DOCKLESS}/{document}.json", exc=ClientError())
    mock_feed(aioclient_mock, "v3_dockless")
    await _poll(hass, freezer)
    assert hass.states.async_all("geo_location") == []

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3_dockless")
    await _poll(hass, freezer)
    assert len(_distances(hass)) == 3


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_events_follow_a_zone_area(hass: HomeAssistant) -> None:
    """Test an area's events follow its zone; another area's stay when it goes."""
    work = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ZoneEntityStateAttribute.RADIUS: 500,
    }
    hass.states.async_set("zone.work", "0", work)
    around_sc1 = {CONF_LATITUDE: 40.701, CONF_LONGITUDE: -74.0, CONF_RADIUS: 50}
    await _setup(
        hass,
        _area("work", {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500}),
        _area("sc1", around_sc1),
    )
    assert _distances(hass) == pytest.approx([0.0, 333.6, 337.2], abs=0.5)

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    assert _distances(hass) == pytest.approx([0.0], abs=0.1)

    hass.states.async_set("zone.work", "0", work)
    await hass.async_block_till_done()
    assert _distances(hass) == pytest.approx([0.0, 333.6, 337.2], abs=0.5)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_events_follow_a_tracker_area(hass: HomeAssistant) -> None:
    """Test a tracker area's events follow the tracker."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    await _setup(hass, _area("alex", {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}))
    assert len(_distances(hass)) == 3

    hass.states.async_set(
        "person.alex", "not_home", {**ALEX, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert _distances(hass) == pytest.approx([0.0], abs=0.1)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_distances_in_feet_on_us_customary(hass: HomeAssistant) -> None:
    """Test distances are in feet when Home Assistant uses US customary units."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup(hass, _area("home", HOME_AREA))
    scooter = hass.states.get("geo_location.scooter")
    assert float(scooter.state) == pytest.approx(364.8, abs=0.3)
    assert scooter.attributes["unit_of_measurement"] == "ft"


def test_positions_are_not_recorded() -> None:
    """Test the recorder leaves out the attributes that change with every ride."""
    assert GbfsVehicleEvent._unrecorded_attributes == frozenset(
        {"source", "latitude", "longitude"}
    )


async def test_type_change_replaces_the_event(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle whose type changes gets an event named for the new type."""
    mock_feed(aioclient_mock, "v3_dockless")
    await _setup(hass, _area("home", HOME_AREA))

    def retype_sc1(document: dict[str, Any]) -> None:
        for vehicle in document["data"]["vehicles"]:
            if vehicle["vehicle_id"] == "sc1":
                vehicle["vehicle_type_id"] = "ebike"

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": retype_sc1}, "v3_dockless"
    )
    await _poll(hass, freezer)
    assert hass.states.get("geo_location.scooter") is None
    assert sorted(state.name for state in hass.states.async_all("geo_location")) == [
        "E-bike",
        "E-bike",
        "Scooter",
    ]


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_vehicle_gone_before_its_event_is_added(hass: HomeAssistant) -> None:
    """Test an event whose vehicle leaves before it's added removes itself once added.

    The next update comes while the first new event is being added and
    before the second one's add has started.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extras = (
        replace(data.vehicles[0], id="extra1", latitude=40.7001),
        replace(data.vehicles[0], id="extra2", latitude=40.7002),
    )
    with _adding_waits_once():
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, *extras))
        )
        # Neither new event has been added yet.
        assert len(hass.states.async_all("geo_location")) == 3
        coordinator.async_set_updated_data(data)
        await hass.async_block_till_done()
    states = hass.states.async_all("geo_location")
    assert len(states) == 3
    assert {state.attributes["latitude"] for state in states}.isdisjoint(
        {40.7001, 40.7002}
    )


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_unload_removes_events(hass: HomeAssistant) -> None:
    """Test unloading the system removes its events."""
    entry = await _setup(hass, _area("home", HOME_AREA))
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.async_all("geo_location") == []


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_entity_ids_taken_elsewhere_are_skipped(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test events skip entity IDs another entity has, by state or registration."""
    hass.states.async_set("geo_location.scooter", "0")
    entity_registry.async_get_or_create(
        "geo_location", "other", "scooter_2", suggested_object_id="scooter_2"
    )
    await _setup(hass, _area("home", HOME_AREA))
    assert {
        state.entity_id: round(float(state.state), 1)
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == "mobility_data"
    } == {
        "geo_location.scooter_3": 111.2,
        "geo_location.scooter_4": 333.6,
        "geo_location.e_bike": 337.2,
    }


async def test_freed_entity_ids_are_reused_lowest_first(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new event takes the lowest entity ID a gone event freed."""
    mock_feed(aioclient_mock, "v3_dockless")
    await _setup(hass, _area("home", HOME_AREA))

    def replace_scooters(*new_ids: str) -> Callable[[dict[str, Any]], None]:
        def edit(document: dict[str, Any]) -> None:
            vehicles = document["data"]["vehicles"]
            sc1 = next(v for v in vehicles if v["vehicle_id"] == "sc1")
            vehicles[:] = [v for v in vehicles if v["vehicle_id"] not in {"sc1", "sc2"}]
            vehicles += [{**sc1, "vehicle_id": vehicle_id} for vehicle_id in new_ids]

        return edit

    def scooters() -> set[str]:
        return {
            state.entity_id
            for state in hass.states.async_all("geo_location")
            if state.name == "Scooter"
        }

    # Both scooters leave and one comes: it takes the lower freed number.
    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": replace_scooters("sc8")}, "v3_dockless"
    )
    await _poll(hass, freezer)
    assert scooters() == {"geo_location.scooter"}

    await serve_edited_feed(
        hass,
        aioclient_mock,
        {"vehicle_status": replace_scooters("sc8", "sc9")},
        "v3_dockless",
    )
    await _poll(hass, freezer)
    assert scooters() == {"geo_location.scooter", "geo_location.scooter_2"}


async def test_entity_id_freed_while_others_stay_is_reused(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new event takes the entity ID one of several alike freed."""
    mock_feed(aioclient_mock, "v3_dockless")
    await _setup(hass, _area("home", HOME_AREA))

    def replace_sc1(document: dict[str, Any]) -> None:
        vehicles = document["data"]["vehicles"]
        sc1 = next(v for v in vehicles if v["vehicle_id"] == "sc1")
        vehicles.remove(sc1)
        vehicles.append({**sc1, "vehicle_id": "sc8", "lat": 40.7008})

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": replace_sc1}, "v3_dockless"
    )
    await _poll(hass, freezer)
    assert {
        state.entity_id: state.attributes["latitude"]
        for state in hass.states.async_all("geo_location")
    } == {
        "geo_location.scooter": 40.7008,
        "geo_location.scooter_2": 40.703,
        "geo_location.e_bike": 40.7,
    }
    _assert_ids_held(hass)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_update_while_unloading_adds_no_event(hass: HomeAssistant) -> None:
    """Test an update between the events' removal and the unload's end adds none.

    Unloading removes the platform's entities before it stops the listeners.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extra = replace(data.vehicles[0], id="extra", latitude=40.7001)
    (platform,) = (
        platform
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.domain == "geo_location"
    )
    reset = platform.async_reset

    async def reset_then_update() -> None:
        await reset()
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, extra))
        )

    with patch.object(platform, "async_reset", reset_then_update):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.async_all("geo_location") == []


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_change_that_moves_no_circle_rescans_nothing(
    hass: HomeAssistant,
) -> None:
    """Test a followed tracker's change that doesn't move its area rescans nothing."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup(
        hass, _area("alex", {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500})
    )
    coordinator = entry.runtime_data
    # Vehicles a rescan would find none of, set without telling the listeners.
    coordinator.data = replace(coordinator.data, vehicles=())
    hass.states.async_set("person.alex", "not_home", {**ALEX, "battery_level": 50})
    await hass.async_block_till_done()
    assert len(_distances(hass)) == 3

    moved = {**ALEX, EntityStateAttribute.LATITUDE: 40.7001, "battery_level": 50}
    hass.states.async_set("person.alex", "not_home", moved)
    await hass.async_block_till_done()
    assert _distances(hass) == []


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_vehicle_moves_while_its_event_is_added(hass: HomeAssistant) -> None:
    """Test an event added after its vehicle moved shows the latest position."""
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extra = replace(data.vehicles[0], id="extra", latitude=40.7001)
    with _adding_waits_once():
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, extra))
        )
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, replace(extra, latitude=40.7003)))
        )
        await hass.async_block_till_done()
    latitudes = {
        state.attributes["latitude"] for state in hass.states.async_all("geo_location")
    }
    assert 40.7003 in latitudes
    assert 40.7001 not in latitudes
    assert len(_distances(hass)) == 4


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_entity_id_of_an_event_gone_before_its_add_is_kept(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an event gone before its add keeps its entity ID until it's removed.

    It's still added under that ID, so a new event can't take it meanwhile.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    first = replace(data.vehicles[0], id="first", latitude=40.7001)
    second = replace(data.vehicles[0], id="second", latitude=40.7003)
    with _adding_waits_once():
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, first))
        )
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, second))
        )
        await hass.async_block_till_done()
    assert hass.states.get("geo_location.scooter_3") is None
    assert hass.states.get("geo_location.scooter_4").attributes["latitude"] == 40.7003
    assert len(_distances(hass)) == 4
    assert "already exists" not in caplog.text


async def test_names_whose_entity_ids_meet(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a name whose entity ID another name's numbering took gets the next one."""

    def rename_types(document: dict[str, Any]) -> None:
        names = {"scooter": "Kick", "ebike": "Kick 2"}
        for vehicle_type in document["data"]["vehicle_types"]:
            vehicle_type["name"] = [
                {"text": names[vehicle_type["vehicle_type_id"]], "language": "en"}
            ]

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_types": rename_types}, "v3_dockless"
    )
    await _setup(hass, _area("home", HOME_AREA))
    # As Home Assistant names them, one by one in feed order: sc1, sc2, eb1.
    assert sorted(
        (state.entity_id, state.name) for state in hass.states.async_all("geo_location")
    ) == [
        ("geo_location.kick", "Kick"),
        ("geo_location.kick_2", "Kick"),
        ("geo_location.kick_2_2", "Kick 2"),
    ]


async def test_entity_ids_of_long_names_are_valid(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a number's suffix after a cut name doesn't follow an underscore."""
    long_name = "a" * 239 + " bike"

    def rename_scooters(document: dict[str, Any]) -> None:
        for vehicle_type in document["data"]["vehicle_types"]:
            if vehicle_type["vehicle_type_id"] == "scooter":
                vehicle_type["name"] = [{"text": long_name, "language": "en"}]

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_types": rename_scooters}, "v3_dockless"
    )
    await _setup(hass, _area("home", HOME_AREA))
    scooters = sorted(
        state.entity_id
        for state in hass.states.async_all("geo_location")
        if state.name == long_name
    )
    assert scooters == [
        "geo_location." + "a" * 239 + "_2",
        "geo_location." + "a" * 239 + "_bi",
    ]
    assert all(valid_entity_id(entity_id) for entity_id in scooters)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_event_not_added_is_made_again(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a vehicle whose event the platform didn't add gets one at the next update.

    Here another entity takes the event's entity ID while it's being added.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extra = replace(data.vehicles[0], id="extra", latitude=40.7001)
    with_extra = replace(data, vehicles=(*data.vehicles, extra))
    prepare = GbfsVehicleEvent.async_prepare_to_add_to_hass

    async def take_the_entity_id(event: GbfsVehicleEvent) -> None:
        hass.states.async_set(event.entity_id, "0")
        await prepare(event)

    with patch.object(
        GbfsVehicleEvent, "async_prepare_to_add_to_hass", take_the_entity_id
    ):
        coordinator.async_set_updated_data(with_extra)
        await hass.async_block_till_done()
    assert "Entity id already exists - ignoring: geo_location.scooter_3" in caplog.text
    assert _distances(hass) == pytest.approx([0.0, 111.2, 333.6, 337.2], abs=0.5)

    coordinator.async_set_updated_data(with_extra)
    await hass.async_block_till_done()
    assert hass.states.get("geo_location.scooter_4").attributes["latitude"] == 40.7001


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_no_event_added_after_a_failed_unload(hass: HomeAssistant) -> None:
    """Test an update after an unload failed past the events' removal adds none.

    The listeners are only stopped when unloading succeeds.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extra = replace(data.vehicles[0], id="extra", latitude=40.7001)
    (sensors,) = (
        platform
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.domain == "sensor"
    )
    with patch.object(sensors, "async_reset", side_effect=RuntimeError("stuck")):
        assert not await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    assert hass.states.async_all("geo_location") == []

    coordinator.async_set_updated_data(replace(data, vehicles=(*data.vehicles, extra)))
    await hass.async_block_till_done()
    assert hass.states.async_all("geo_location") == []


async def test_entity_id_freed_by_another_entity_is_taken(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new event takes a lower entity ID once another entity frees it."""
    mock_feed(aioclient_mock, "v3_dockless")
    hass.states.async_set("geo_location.scooter", "0")
    await _setup(hass, _area("home", HOME_AREA))
    assert hass.states.get("geo_location.scooter_2").attributes["latitude"] == 40.701

    hass.states.async_remove("geo_location.scooter")

    def add_scooter(document: dict[str, Any]) -> None:
        vehicles = document["data"]["vehicles"]
        sc1 = next(v for v in vehicles if v["vehicle_id"] == "sc1")
        vehicles.append({**sc1, "vehicle_id": "sc9", "lat": 40.7008})

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": add_scooter}, "v3_dockless"
    )
    await _poll(hass, freezer)
    assert hass.states.get("geo_location.scooter").attributes["latitude"] == 40.7008


async def _setup_second_system(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> MockConfigEntry:
    """Set up another system, a copy of the dockless one: its names are the same."""
    for name in ("gbfs", "system_information", "vehicle_types", "vehicle_status"):
        document = load_fixture(f"gbfs/v3_dockless/{name}.json", DOMAIN)
        aioclient_mock.get(
            f"{BASE_URL}/other/{name}.json",
            text=document.replace("/v3_dockless/", "/other/").replace(
                "example_scooters", "other_scooters"
            ),
        )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other Scooters",
        unique_id="other_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: f"{BASE_URL}/other/gbfs.json"},
        subentries_data=[_area("home", HOME_AREA)],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _with_scooters(entry: MockConfigEntry, *ids: str) -> None:
    """Update a system's vehicles with more scooters, just north of the center."""
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extra = tuple(
        replace(data.vehicles[0], id=vehicle_id, latitude=40.7 + (index + 1) * 1e-5)
        for index, vehicle_id in enumerate(ids)
    )
    coordinator.async_set_updated_data(replace(data, vehicles=(*data.vehicles, *extra)))


def _assert_ids_held(hass: HomeAssistant) -> None:
    """Assert the IDs held are the events' and, without any, nothing is kept."""
    entity_ids = hass.data[DATA_ENTITY_IDS]
    held = {
        state.entity_id
        for state in hass.states.async_all("geo_location")
        if state.attributes.get("source") == "mobility_data"
    }
    assert entity_ids._held == held
    assert sum(entity_ids._holders.values()) == len(held)
    if not held:
        assert entity_ids._next == entity_ids._free == entity_ids._holders == {}


async def test_systems_with_the_same_names(
    hass: HomeAssistant,
    mock_dockless_feed: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test systems naming vehicles alike get distinct entity IDs, lowest first.

    Even for events both name before either is added.
    """
    first = await _setup(hass, _area("home", HOME_AREA))
    second = await _setup_second_system(hass, mock_dockless_feed)
    with _adding_waits_once():
        _with_scooters(first, "first")
        _with_scooters(second, "second")
        await hass.async_block_till_done()
    assert sorted(
        (state.entity_id, state.attributes["latitude"])
        for state in hass.states.async_all("geo_location")
    ) == [
        ("geo_location.e_bike", 40.7),
        ("geo_location.e_bike_2", 40.7),
        ("geo_location.scooter", 40.701),
        ("geo_location.scooter_2", 40.703),
        ("geo_location.scooter_3", 40.701),
        ("geo_location.scooter_4", 40.703),
        ("geo_location.scooter_5", 40.70001),
        ("geo_location.scooter_6", 40.70001),
    ]
    assert "already exists" not in caplog.text
    _assert_ids_held(hass)

    assert await hass.config_entries.async_unload(first.entry_id)
    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()
    _assert_ids_held(hass)


async def test_entity_ids_another_system_holds_are_skipped_at_once(
    hass: HomeAssistant, mock_dockless_feed: AiohttpClientMocker
) -> None:
    """Test naming events tries few IDs, whatever the IDs another system holds."""
    first = await _setup(hass, _area("home", HOME_AREA))
    second = await _setup_second_system(hass, mock_dockless_feed)
    count = 200
    _with_scooters(first, *(f"first{index}" for index in range(count)))
    await hass.async_block_till_done()
    available = _EntityIds._available
    tried: list[str] = []

    def count_tries(entity_ids: _EntityIds, entity_id: str) -> bool:
        tried.append(entity_id)
        return available(entity_ids, entity_id)

    with patch.object(_EntityIds, "_available", count_tries):
        _with_scooters(second, *(f"second{index}" for index in range(count)))
        await hass.async_block_till_done()
    assert len(_distances(hass)) == 6 + 2 * count
    assert len(tried) <= 2 * count


async def test_entity_ids_held_follow_the_events(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the IDs held are the events', through a failed poll and an unload."""
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await _setup(hass, _area("home", HOME_AREA))
    _assert_ids_held(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{DOCKLESS}/vehicle_status.json", exc=ClientError())
    mock_feed(aioclient_mock, "v3_dockless")
    await _poll(hass, freezer)
    assert hass.states.async_all("geo_location") == []
    _assert_ids_held(hass)

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3_dockless")
    await _poll(hass, freezer)
    assert len(_distances(hass)) == 3
    _assert_ids_held(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    _assert_ids_held(hass)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_event_added_while_unloading_is_removed(hass: HomeAssistant) -> None:
    """Test an event whose add was under way when unloading started goes too.

    Unloading removes only the events already added.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    with _adding_waits_once():
        _with_scooters(entry, "late")
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.async_all("geo_location") == []
    _assert_ids_held(hass)


async def test_blank_type_name_is_no_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a vehicle type whose published name is blank is named after its group."""

    def blank_scooter_name(document: dict[str, Any]) -> None:
        for vehicle_type in document["data"]["vehicle_types"]:
            if vehicle_type["vehicle_type_id"] == "scooter":
                vehicle_type["name"] = [{"text": " ", "language": "en"}]

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_types": blank_scooter_name}, "v3_dockless"
    )
    await _setup(hass, _area("home", HOME_AREA))
    assert sorted(
        (state.entity_id, state.name) for state in hass.states.async_all("geo_location")
    ) == [
        ("geo_location.e_bike", "E-bike"),
        ("geo_location.scooter", "Scooter"),
        ("geo_location.scooter_2", "Scooter"),
    ]


@pytest.mark.usefixtures("mock_dockless_feed")
@pytest.mark.parametrize("adding_waits", [False, True])
async def test_reload_keeps_the_entity_ids(
    hass: HomeAssistant, adding_waits: bool
) -> None:
    """Test reloading a system gives its events the entity IDs they had."""
    entry = await _setup(hass, _area("home", HOME_AREA))
    before = {
        state.entity_id: state.attributes["latitude"]
        for state in hass.states.async_all("geo_location")
    }
    with _adding_waits_once() if adding_waits else nullcontext():
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert {
        state.entity_id: state.attributes["latitude"]
        for state in hass.states.async_all("geo_location")
    } == before
    assert set(before) == {
        "geo_location.scooter",
        "geo_location.scooter_2",
        "geo_location.e_bike",
    }
    _assert_ids_held(hass)
