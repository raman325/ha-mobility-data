"""Tests for the closest-vehicle trackers of GBFS areas."""

from collections.abc import Callable
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from aiomobilitydatabase.feeds import great_circle_m
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.device_tracker import TrackerEntity
from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_RADIUS,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.util.unit_conversion import DistanceConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mobility_data.const import DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import UPDATE_INTERVAL
from custom_components.mobility_data.gbfs.sensor import VEHICLE_GROUP_KEYS

from . import (
    DOCKLESS_TYPES_URL,
    DOCKLESS_VEHICLES_URL,
    HOME_AREA,
    area_subentry,
    mock_feed,
    serve_edited_feed,
    setup_dockless,
)

INTEGRATION = Path(__file__).parents[2] / "custom_components" / "mobility_data"
CLOSEST = "device_tracker.near_home_closest_vehicle"
SECOND = "device_tracker.near_home_2nd_closest_vehicle"
THIRD = "device_tracker.near_home_3rd_closest_vehicle"
NEAR_HOME = area_subentry("Near home", HOME_AREA)
ALEX = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ATTR_FRIENDLY_NAME: "Alex",
}


def _edit_vehicle(vehicle_id: str, **fields: Any) -> Callable[[dict[str, Any]], None]:
    """Return a vehicle_status edit setting fields of one vehicle."""

    def edit(document: dict[str, Any]) -> None:
        for vehicle in document["data"]["vehicles"]:
            if vehicle["vehicle_id"] == vehicle_id:
                vehicle.update(fields)

    return edit


def _tracker(hass: HomeAssistant, entity_id: str) -> TrackerEntity:
    """Return the tracker entity."""
    (platform,) = (
        platform
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.domain == Platform.DEVICE_TRACKER
    )
    tracker = platform.entities[entity_id]
    assert isinstance(tracker, TrackerEntity)
    return tracker


@pytest.mark.usefixtures("mock_dockless_feed", "entity_registry_enabled_by_default")
async def test_trackers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test an area's three trackers."""
    with patch.dict(
        "custom_components.mobility_data.PLATFORMS",
        {FeedType.GBFS: [Platform.DEVICE_TRACKER]},
    ):
        entry = await setup_dockless(hass, NEAR_HOME)
        await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_second_and_third_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test only the closest is enabled, and all three are on the area's device."""
    entry = await setup_dockless(hass, NEAR_HOME)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "example_scooters_area_area_1"), entry.entry_id
    )
    assert device is not None
    for entity_id, unique_id, disabled in (
        (CLOSEST, "example_scooters_area_area_1_closest_vehicle_1", False),
        (SECOND, "example_scooters_area_area_1_closest_vehicle_2", True),
        (THIRD, "example_scooters_area_area_1_closest_vehicle_3", True),
    ):
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.unique_id == unique_id
        assert entity.device_id == device.id
        assert entity.disabled == disabled
        assert entity.disabled_by == (
            er.RegistryEntryDisabler.INTEGRATION if disabled else None
        )
    assert hass.states.get(CLOSEST) is not None
    assert hass.states.get(SECOND) is None
    assert hass.states.get(THIRD) is None


@pytest.mark.usefixtures("mock_dockless_feed", "entity_registry_enabled_by_default")
async def test_slots_follow_the_ranking(hass: HomeAssistant) -> None:
    """Test each slot shows its rank's vehicle, with type, distance and range."""
    await setup_dockless(hass, NEAR_HOME)
    expected = {
        CLOSEST: (40.701, -74.0, "Scooter", "scooter", 111.2, 12000.0),
        SECOND: (40.703, -74.0, "Scooter", "scooter", 333.6, 9000.0),
        THIRD: (40.7, -74.004, "E-bike", "e_bike", 337.2, 30000.0),
    }
    for entity_id, (lat, lon, name, group, distance, current_range) in expected.items():
        state = hass.states.get(entity_id)
        assert state.state == "not_home"
        attributes = state.attributes
        assert attributes[EntityStateAttribute.LATITUDE] == lat
        assert attributes[EntityStateAttribute.LONGITUDE] == lon
        assert attributes["vehicle_type"] == name
        assert attributes["vehicle_group"] == group
        assert attributes["distance"] == distance
        assert attributes["current_range"] == current_range
        # Not published by the fixture: left out.
        assert "current_fuel_percent" not in attributes
        assert "rental_uris" not in attributes


async def test_fuel_and_rental_uris(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the fuel and the rental links, when published."""
    uris = {
        "android": "https://example.com/android/sc1",
        "ios": "https://example.com/ios/sc1",
        "web": "https://example.com/web/sc1",
    }
    await serve_edited_feed(
        hass,
        aioclient_mock,
        {
            "vehicle_status": _edit_vehicle(
                "sc1", current_fuel_percent=0.65, rental_uris=uris
            )
        },
        "v3_dockless",
    )
    await setup_dockless(hass, NEAR_HOME)
    attributes = hass.states.get(CLOSEST).attributes
    assert attributes["current_fuel_percent"] == 0.65
    assert attributes["rental_uris"] == uris


def _blank_name(document: dict[str, Any]) -> None:
    document["data"]["vehicle_types"][0]["name"] = [{"text": "  ", "language": "en"}]


def _no_name(document: dict[str, Any]) -> None:
    del document["data"]["vehicle_types"][0]["name"]


@pytest.mark.parametrize("edit", [_blank_name, _no_name], ids=["blank", "missing"])
async def test_vehicle_type_left_out_without_a_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, edit: Any
) -> None:
    """Test a type without a name, or with a blank one, shows only its group."""
    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_types": edit}, "v3_dockless"
    )
    await setup_dockless(hass, NEAR_HOME)
    attributes = hass.states.get(CLOSEST).attributes
    assert "vehicle_type" not in attributes
    assert attributes["vehicle_group"] == "scooter"


def _sc1_without_type(document: dict[str, Any]) -> None:
    for vehicle in document["data"]["vehicles"]:
        if vehicle["vehicle_id"] == "sc1":
            del vehicle["vehicle_type_id"]


@pytest.mark.parametrize(
    "edit",
    [_edit_vehicle("sc1", vehicle_type_id="ghost"), _sc1_without_type],
    ids=["unpublished", "none"],
)
async def test_vehicle_without_a_known_type_shows_neither(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, edit: Any
) -> None:
    """Test a vehicle of no type, or one not in vehicle_types, has no type or group."""
    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": edit}, "v3_dockless"
    )
    await setup_dockless(hass, NEAR_HOME)
    attributes = hass.states.get(CLOSEST).attributes
    assert "vehicle_type" not in attributes
    assert "vehicle_group" not in attributes
    assert attributes["distance"] == 111.2


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_lengths_in_feet_on_us_customary(hass: HomeAssistant) -> None:
    """Test the distance and range follow Home Assistant's unit system."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await setup_dockless(hass, NEAR_HOME)
    attributes = hass.states.get(CLOSEST).attributes

    def feet(meters: float) -> float:
        return round(
            DistanceConverter.convert(meters, UnitOfLength.METERS, UnitOfLength.FEET),
            1,
        )

    assert attributes["distance"] == feet(great_circle_m(40.7, -74.0, 40.701, -74.0))
    assert attributes["current_range"] == feet(12000)


@pytest.mark.usefixtures("mock_dockless_feed", "entity_registry_enabled_by_default")
async def test_empty_slots_unavailable(hass: HomeAssistant) -> None:
    """Test slots beyond the area's vehicles are unavailable."""
    small = {**HOME_AREA, CONF_RADIUS: 150}
    await setup_dockless(hass, area_subentry("Near home", small))
    assert hass.states.get(CLOSEST).attributes["distance"] == 111.2
    assert hass.states.get(SECOND).state == STATE_UNAVAILABLE
    assert hass.states.get(THIRD).state == STATE_UNAVAILABLE
    # Read directly, as the state machine doesn't while unavailable: no vehicle.
    second = _tracker(hass, SECOND)
    assert second.latitude is None
    assert second.longitude is None
    assert second.extra_state_attributes is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_next_vehicle_moves_up_when_one_is_rented(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a slot follows its rank: the next vehicle moves up."""
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await setup_dockless(hass, NEAR_HOME)
    await serve_edited_feed(
        hass,
        aioclient_mock,
        {"vehicle_status": _edit_vehicle("sc1", is_reserved=True)},
        "v3_dockless",
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(CLOSEST).attributes["distance"] == 333.6
    assert hass.states.get(SECOND).attributes["distance"] == 337.2
    assert hass.states.get(THIRD).state == STATE_UNAVAILABLE


async def test_unchanged_poll_is_no_new_state(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll that moves nothing writes the tracker, but no new state.

    A tracker forces each write by default, which would record a new state
    at every poll.
    """
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await setup_dockless(hass, NEAR_HOME)
    before = hass.states.get(CLOSEST)
    # Read now: a write of the same state reports it on the same object.
    reported, updated = before.last_reported, before.last_updated
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    freezer.tick(timedelta(seconds=1))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    after = hass.states.get(CLOSEST)
    # Written at the poll...
    assert after.last_reported > reported
    # ...as the same state.
    assert after.last_updated == updated
    assert [event for event in changes if event.data[ATTR_ENTITY_ID] == CLOSEST] == []


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_follows_its_zone(hass: HomeAssistant) -> None:
    """Test the tracker of an area following a zone follows it, unavailable without it."""
    work = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ZoneEntityStateAttribute.RADIUS: 500,
        ATTR_FRIENDLY_NAME: "Work",
    }
    hass.states.async_set("zone.work", "0", work)
    await setup_dockless(
        hass, area_subentry("Work", {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500})
    )
    closest = "device_tracker.work_closest_vehicle"
    assert hass.states.get(closest).attributes["distance"] == 111.2

    hass.states.async_set(
        "zone.work", "0", {**work, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    state = hass.states.get(closest)
    assert state.attributes[EntityStateAttribute.LATITUDE] == 40.72
    assert state.attributes["distance"] == 0.0

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    assert hass.states.get(closest).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_tracker_area_follows_its_tracker(hass: HomeAssistant) -> None:
    """Test a tracker area's tracker follows the person."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    await setup_dockless(
        hass,
        area_subentry("Alex", {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}),
    )
    closest = "device_tracker.alex_closest_vehicle"
    assert hass.states.get(closest).attributes["distance"] == 111.2

    hass.states.async_set(
        "person.alex", "not_home", {**ALEX, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert hass.states.get(closest).attributes["distance"] == 0.0


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("failing_url", [DOCKLESS_TYPES_URL, DOCKLESS_VEHICLES_URL])
async def test_unavailable_while_polls_fail(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, failing_url: str
) -> None:
    """Test a failed poll, or vehicle fetch, never leaves a stale position."""
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await setup_dockless(hass, NEAR_HOME)

    aioclient_mock.clear_requests()
    aioclient_mock.get(failing_url, exc=ClientError())
    mock_feed(aioclient_mock, "v3_dockless")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    for entity_id in (CLOSEST, SECOND, THIRD):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3_dockless")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(CLOSEST).attributes["distance"] == 111.2


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_unload(hass: HomeAssistant) -> None:
    """Test unloading the system leaves the trackers unavailable."""
    entry = await setup_dockless(hass, NEAR_HOME)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CLOSEST).state == STATE_UNAVAILABLE


async def _step(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move time on, running what's due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_system_unpolled_while_every_area_entity_is_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a system whose only area has every entity disabled isn't polled.

    Nothing else could keep it polling: the system has no stations, and the
    area isn't shown on the map. Enabling one of the area's entities polls
    again.
    """
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await setup_dockless(hass, NEAR_HOME)
    requests = aioclient_mock.call_count
    await _step(hass, freezer, UPDATE_INTERVAL)
    assert aioclient_mock.call_count > requests

    area_entities = [
        entity
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.config_subentry_id == "area_1"
    ]
    assert {entity.domain for entity in area_entities} == {
        Platform.DEVICE_TRACKER,
        Platform.SENSOR,
    }
    for entity in area_entities:
        if not entity.disabled:
            entity_registry.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CLOSEST) is None
    requests = aioclient_mock.call_count
    await _step(hass, freezer, UPDATE_INTERVAL)
    await _step(hass, freezer, UPDATE_INTERVAL)
    assert aioclient_mock.call_count == requests

    # Home Assistant reloads the system a while after an entity is enabled.
    entity_registry.async_update_entity(CLOSEST, disabled_by=None)
    await _step(hass, freezer, timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))
    assert hass.states.get(CLOSEST).attributes["distance"] == 111.2
    requests = aioclient_mock.call_count
    await _step(hass, freezer, UPDATE_INTERVAL)
    assert aioclient_mock.call_count > requests
    assert hass.states.get(CLOSEST).attributes["distance"] == 111.2


def _translations() -> dict[str, Any]:
    """Return the trackers' translations."""
    strings: dict[str, Any] = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )["entity"]["device_tracker"]
    return strings


TRACKER_KEYS = ("closest_vehicle", "second_closest_vehicle", "third_closest_vehicle")


def test_vehicle_groups_translated() -> None:
    """Test every tracker translates every vehicle group it can show."""
    strings = _translations()
    for key in TRACKER_KEYS:
        assert set(strings[key]["state_attributes"]["vehicle_group"]["state"]) == set(
            VEHICLE_GROUP_KEYS.values()
        )


async def test_every_attribute_named(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test every tracker names exactly the attributes it can show."""
    await serve_edited_feed(
        hass,
        aioclient_mock,
        {
            "vehicle_status": _edit_vehicle(
                "sc1",
                current_fuel_percent=0.65,
                rental_uris={"web": "https://example.com/web/sc1"},
            )
        },
        "v3_dockless",
    )
    await setup_dockless(hass, NEAR_HOME)
    # Published in full: a type with a name and group, range, fuel and links.
    attributes = _tracker(hass, CLOSEST).extra_state_attributes
    assert attributes is not None
    assert len(attributes) == 6
    strings = _translations()
    for key in TRACKER_KEYS:
        assert set(strings[key]["state_attributes"]) == set(attributes)
