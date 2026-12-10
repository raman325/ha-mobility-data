"""Tests for the GBFS area helpers."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from unittest.mock import Mock, patch

from aiohttp import ClientError
from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import GbfsVehicle
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_RADIUS,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import async_get_platforms

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gbfs.area import (
    AreaVehicles,
    distances_in,
    vehicles_in,
    vehicles_in_any,
)
from custom_components.mobility_data.gbfs.coordinator import GbfsCoordinator

from . import (
    DOCKLESS_TYPES_URL,
    DOCKLESS_VEHICLES_URL,
    HOME_AREA,
    area_subentry,
    mock_feed,
    serve_edited_feed,
    setup_dockless,
)

HOME = Circle(latitude=40.7, longitude=-74.0, radius_m=500)
WORK = Circle(latitude=40.704, longitude=-74.0, radius_m=500)
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def _vehicle(vehicle_id: str, **fields: Any) -> GbfsVehicle:
    values: dict[str, Any] = {
        "id": vehicle_id,
        "latitude": 40.701,
        "longitude": -74.0,
        "is_reserved": False,
        "is_disabled": False,
        "vehicle_type_id": None,
        "current_range_m": None,
        "current_fuel_percent": None,
        "last_reported": None,
        "station_id": None,
        "home_station_id": None,
        "pricing_plan_id": None,
        "rental_uris": None,
    }
    values.update(fields)
    return GbfsVehicle(**values)


def test_vehicles_in_leaves_out_unrentable_docked_and_outside() -> None:
    """Test only free-floating, rentable vehicles inside count."""
    vehicles = [
        _vehicle("free"),
        _vehicle("reserved", is_reserved=True),
        _vehicle("disabled", is_disabled=True),
        _vehicle("reserved_unknown", is_reserved=None),
        _vehicle("disabled_unknown", is_disabled=None),
        _vehicle("docked", station_id="hub"),
        _vehicle("far", latitude=40.72),
        _vehicle("unplaced", latitude=None, longitude=None),
    ]
    assert [vehicle.id for vehicle in vehicles_in(HOME, vehicles, NOW)] == ["free"]


def test_vehicles_in_leaves_out_vehicles_no_longer_available() -> None:
    """Test a vehicle counts only until its availability ends, if that is known.

    One whose end of availability can't be read may be past it: unknown
    isn't available.
    """
    vehicles = [
        _vehicle("until_later", available_until=NOW + timedelta(minutes=1)),
        _vehicle("until_now", available_until=NOW),
        _vehicle("until_earlier", available_until=NOW - timedelta(minutes=1)),
        _vehicle("until_unreadable", unreadable_fields=("available_until",)),
    ]
    assert [vehicle.id for vehicle in vehicles_in(HOME, vehicles, NOW)] == [
        "until_later"
    ]


def test_vehicles_in_any_lists_each_vehicle_once_by_its_nearest_center() -> None:
    """Test a vehicle in two circles is listed once, at the nearer center's distance."""
    vehicles = (
        _vehicle("work_only", latitude=40.708),  # 889 m from HOME, 444.8 m from WORK
        _vehicle("a"),  # 111.2 m from HOME, 333.6 m from WORK
        _vehicle("b", latitude=40.7035),  # 389.2 m from HOME, 55.6 m from WORK
        _vehicle("docked", station_id="hub"),
        _vehicle("far", latitude=40.72),
    )
    result = vehicles_in_any([HOME, WORK], vehicles, NOW)
    # Circle order, not feed order: HOME's vehicles, then WORK's others.
    assert list(result) == ["a", "b", "work_only"]
    assert result["a"][0] is vehicles[1]
    assert result["a"][1] == pytest.approx(111.2, abs=0.1)
    assert result["b"][0] is vehicles[2]
    assert result["b"][1] == pytest.approx(55.6, abs=0.1)
    assert result["work_only"][0] is vehicles[0]
    assert result["work_only"][1] == pytest.approx(444.8, abs=0.5)


def test_vehicles_in_any_without_circles() -> None:
    """Test no circles list no vehicles."""
    assert vehicles_in_any([], (_vehicle("a"),), NOW) == {}


def test_vehicles_in_any_keeps_the_nearer_of_a_shared_id() -> None:
    """Test two vehicles sharing an id, which breaks the spec, keep the nearer."""
    near, far = _vehicle("same"), _vehicle("same", latitude=40.703)
    result = vehicles_in_any([HOME], (far, near), NOW)
    assert result["same"][0] is near
    assert result["same"][1] == pytest.approx(111.2, abs=0.1)


def test_vehicles_in_any_keeps_the_first_listed_of_equally_near_shared_ids() -> None:
    """Test two vehicles sharing an id at equal distance keep the first listed."""
    first = _vehicle("same", latitude=40.701)
    second = _vehicle("same", latitude=40.701)
    result = vehicles_in_any([HOME], (first, second), NOW)
    assert result["same"][0] is first
    assert result["same"][1] == pytest.approx(111.2, abs=0.1)


def test_distances_in_keeps_feed_order() -> None:
    """Test each counted vehicle comes with its distance from the center, in feed order."""
    far = _vehicle("far", latitude=40.703)
    near = _vehicle("near", latitude=40.701)
    reserved = _vehicle("reserved", latitude=40.7005, is_reserved=True)
    assert [
        (vehicle.id, round(distance, 1))
        for vehicle, distance in distances_in(HOME, [far, reserved, near], NOW)
    ] == [("far", 333.6), ("near", 111.2)]


WORK_ZONE = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ZoneEntityStateAttribute.RADIUS: 500,
    ATTR_FRIENDLY_NAME: "Work",
}


def _ranking(area: AreaVehicles) -> list[tuple[str, float]]:
    return [(vehicle.id, round(distance, 1)) for vehicle, distance in area.ranked]


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_vehicles_rank_nearest_first(hass: HomeAssistant) -> None:
    """Test an area ranks the vehicles it counts, nearest first."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    area.async_add_listener(Mock())
    assert area.available
    assert area.circle == Circle(latitude=40.7, longitude=-74.0, radius_m=500)
    assert _ranking(area) == [("sc1", 111.2), ("sc2", 333.6), ("eb1", 337.2)]
    assert {
        type_id: vehicle_type.name
        for type_id, vehicle_type in area.vehicle_types.items()
    } == {"scooter": "Scooter", "ebike": "E-bike"}


async def test_area_vehicles_ties_keep_feed_order(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test equally near vehicles keep the feed's order, not their IDs'."""

    def tie(document: dict[str, Any]) -> None:
        for vehicle in document["data"]["vehicles"]:
            if vehicle["vehicle_id"] == "eb1":
                vehicle["lat"], vehicle["lon"] = 40.701, -74.0

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": tie}, "v3_dockless"
    )
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    area.async_add_listener(Mock())
    assert _ranking(area) == [
        ("sc1", 111.2),
        ("eb1", 111.2),
        ("sc2", 333.6),
    ]


@pytest.mark.parametrize("failing_url", [DOCKLESS_TYPES_URL, DOCKLESS_VEHICLES_URL])
async def test_area_vehicles_unavailable_while_polls_fail(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, failing_url: str
) -> None:
    """Test a failed poll, or a failed vehicle fetch, clears the ranking."""
    mock_feed(aioclient_mock, "v3_dockless")
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    listener = Mock()
    area.async_add_listener(listener)

    aioclient_mock.clear_requests()
    aioclient_mock.get(failing_url, exc=ClientError())
    mock_feed(aioclient_mock, "v3_dockless")
    await entry.runtime_data.async_refresh()
    assert not area.available
    assert area.ranked == ()
    listener.assert_called_once_with()

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3_dockless")
    await entry.runtime_data.async_refresh()
    assert area.available
    assert len(area.ranked) == 3


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_vehicles_follow_the_circle(hass: HomeAssistant) -> None:
    """Test an area re-ranks when its circle moves or goes, not on other changes."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    entry = await setup_dockless(
        hass, area_subentry("Work", {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500})
    )
    area = entry.runtime_data.areas["area_1"]
    listener = Mock()
    area.async_add_listener(listener)

    # Someone entering the zone moves nothing.
    hass.states.async_set("zone.work", "1", WORK_ZONE)
    await hass.async_block_till_done()
    listener.assert_not_called()

    hass.states.async_set(
        "zone.work", "1", {**WORK_ZONE, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    listener.assert_called_once_with()
    assert _ranking(area) == [("sc5", 0.0)]

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    assert not area.available
    assert area.circle is None
    assert area.ranked == ()
    assert listener.call_count == 2


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_notify_until_their_listener_is_removed(
    hass: HomeAssistant,
) -> None:
    """Test listeners hear each poll until they stop listening."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    listener = Mock()
    remaining = Mock()
    remove = area.async_add_listener(listener)
    area.async_add_listener(remaining)
    await entry.runtime_data.async_refresh()
    listener.assert_called_once_with()
    remaining.assert_called_once_with()

    remove()
    await entry.runtime_data.async_refresh()
    listener.assert_called_once_with()
    assert remaining.call_count == 2


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_listener_removing_itself(hass: HomeAssistant) -> None:
    """Test a listener may stop listening while it is told; the others are told."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    remove: list[Callable[[], None]] = []
    leaving = Mock(side_effect=lambda: remove.pop()())
    remaining = Mock()
    remove.append(area.async_add_listener(leaving))
    area.async_add_listener(remaining)
    await entry.runtime_data.async_refresh()
    await entry.runtime_data.async_refresh()
    leaving.assert_called_once_with()
    assert remaining.call_count == 2


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_vehicles_inert_while_unloading(hass: HomeAssistant) -> None:
    """Test an update between the entities' removal and the unload's end changes nothing.

    Unloading removes the platforms' entities before it stops the listeners.
    """
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    listener = Mock()
    area.async_add_listener(listener)
    data = coordinator.data
    assert data.vehicles is not None
    extra = replace(data.vehicles[0], id="extra", latitude=40.7001)
    (sensors,) = (
        platform
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.domain == "sensor"
    )
    reset = sensors.async_reset

    async def reset_then_update() -> None:
        await reset()
        coordinator.async_set_updated_data(
            replace(data, vehicles=(*data.vehicles, extra))
        )

    with patch.object(sensors, "async_reset", reset_then_update):
        assert await hass.config_entries.async_unload(entry.entry_id)
    listener.assert_not_called()
    assert "extra" not in {vehicle.id for vehicle, _distance in area.ranked}


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_vehicles_inert_after_a_failed_unload(hass: HomeAssistant) -> None:
    """Test an update after an unload failed past the entities' removal changes nothing.

    The listeners are only stopped when unloading succeeds.
    """
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    listener = Mock()
    area.async_add_listener(listener)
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

    coordinator.async_set_updated_data(replace(data, vehicles=(*data.vehicles, extra)))
    await hass.async_block_till_done()
    listener.assert_not_called()
    assert "extra" not in {vehicle.id for vehicle, _distance in area.ranked}


def _followers(coordinator: GbfsCoordinator) -> int:
    """Return how many listen to the coordinator: it polls while any do."""
    return len(coordinator._listeners)


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_follow_only_while_listened_to(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an area follows the coordinator only while something listens.

    So the coordinator stops polling once no entity is enabled.
    """
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    assert _followers(coordinator) == 0
    assert not area.available
    assert area.ranked == ()

    first = area.async_add_listener(Mock())
    assert _followers(coordinator) == 1
    assert area.available
    assert len(area.ranked) == 3
    second = area.async_add_listener(Mock())
    assert _followers(coordinator) == 1
    first()
    assert _followers(coordinator) == 1
    second()
    assert _followers(coordinator) == 0

    # Unfollowed, a failed poll leaves the ranking as it was.
    aioclient_mock.clear_requests()
    aioclient_mock.get(DOCKLESS_VEHICLES_URL, exc=ClientError())
    mock_feed(aioclient_mock, "v3_dockless")
    await entry.runtime_data.async_refresh()
    assert area.available
    assert len(area.ranked) == 3

    # The next first listener ranks as of now.
    area.async_add_listener(Mock())
    assert not area.available
    assert area.ranked == ()


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_unload_after_the_last_listener_left(
    hass: HomeAssistant,
) -> None:
    """Test unloading after the last listener left unfollows nothing twice."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    area.async_add_listener(Mock())()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_unload_while_listened_to(hass: HomeAssistant) -> None:
    """Test unloading unfollows, once, what a remaining listener started."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    remove = area.async_add_listener(Mock())
    assert await hass.config_entries.async_unload(entry.entry_id)
    # The test's listener stays, so the unload is what unfollows.
    assert _followers(coordinator) == 0
    remove()
    assert _followers(coordinator) == 0


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_not_followed_once_unloading(
    hass: HomeAssistant,
) -> None:
    """Test a first listener after the system unloaded follows nothing."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    area.async_add_listener(Mock())
    assert _followers(coordinator) == 0
    assert area.ranked == ()


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_follow_once_running_despite_earlier_listener(
    hass: HomeAssistant,
) -> None:
    """Test following depends on whether it follows, not on earlier listeners.

    A listener added while the system isn't running follows nothing; one
    added once it runs again follows, though the first still listens.
    """
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    coordinator = entry.runtime_data
    area = coordinator.areas["area_1"]
    early = Mock()
    with patch(
        "custom_components.mobility_data.gbfs.area.entry_is_running",
        return_value=False,
    ):
        area.async_add_listener(early)
    assert _followers(coordinator) == 0
    assert area.ranked == ()

    late = Mock()
    area.async_add_listener(late)
    assert _followers(coordinator) == 1
    assert area.available
    assert area.ranked
    await coordinator.async_refresh()
    early.assert_called_once_with()
    late.assert_called_once_with()


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_vehicles_listener_errors_are_isolated(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a failing listener is logged and the others are still told."""
    entry = await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    area = entry.runtime_data.areas["area_1"]
    failing = Mock(side_effect=RuntimeError("broken"))
    other = Mock()
    area.async_add_listener(failing)
    area.async_add_listener(other)
    with caplog.at_level(logging.ERROR):
        await entry.runtime_data.async_refresh()
    failing.assert_called_once_with()
    other.assert_called_once_with()
    assert "Unexpected error updating listener" in caplog.text
    assert "area Near home of Example Scooters" in caplog.text
    assert "RuntimeError: broken" in caplog.text


@pytest.mark.usefixtures("mock_dockless_feed", "gbfs_without_entities")
async def test_area_vehicles_follow_the_circle_again(hass: HomeAssistant) -> None:
    """Test a new first listener follows the circle again."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    entry = await setup_dockless(
        hass, area_subentry("Work", {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500})
    )
    area = entry.runtime_data.areas["area_1"]
    area.async_add_listener(Mock())()
    listener = Mock()
    area.async_add_listener(listener)

    hass.states.async_set(
        "zone.work", "0", {**WORK_ZONE, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    listener.assert_called_once_with()
    assert _ranking(area) == [("sc5", 0.0)]
