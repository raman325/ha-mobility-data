"""Tests for the GBFS map events."""

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
    CONF_ZONE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    SUBENTRY_TYPE_AREA,
    UPDATE_INTERVAL,
)
from custom_components.mobility_data.gbfs.geo_location import GbfsVehicleEvent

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
    names = sorted(
        (state.name, state.attributes["icon"])
        for state in hass.states.async_all("geo_location")
    )
    assert names == [
        ("E-bike", "mdi:bicycle-electric"),
        ("Kick", "mdi:scooter-electric"),
        ("Kick", "mdi:scooter-electric"),
        ("Vehicle", "mdi:map-marker"),
        ("Vehicle", "mdi:map-marker"),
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
    """Test a zone area's events follow the zone; another area's stay when it goes."""
    work = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ZoneEntityStateAttribute.RADIUS: 500,
    }
    hass.states.async_set("zone.work", "0", work)
    around_sc1 = {CONF_LATITUDE: 40.701, CONF_LONGITUDE: -74.0, CONF_RADIUS: 50}
    await _setup(
        hass, _area("work", {CONF_ZONE: "zone.work"}), _area("sc1", around_sc1)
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

    The platform starts adding at once and, with nothing to wait for, finishes
    before the next update: here adding waits once, as an entity's preparation
    may, so the next update comes while the first new event is being added
    and before the second one's add has started.
    """
    entry = await _setup(hass, _area("home", HOME_AREA))
    coordinator = entry.runtime_data
    data = coordinator.data
    assert data.vehicles is not None
    extras = (
        replace(data.vehicles[0], id="extra1", latitude=40.7001),
        replace(data.vehicles[0], id="extra2", latitude=40.7002),
    )
    prepare = GbfsVehicleEvent.async_prepare_to_add_to_hass

    async def prepare_slowly(event: GbfsVehicleEvent) -> None:
        await asyncio.sleep(0)
        await prepare(event)

    with patch.object(GbfsVehicleEvent, "async_prepare_to_add_to_hass", prepare_slowly):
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
