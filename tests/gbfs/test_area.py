"""Tests for the GBFS area helpers."""

from datetime import UTC, datetime, timedelta
from typing import Any

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import GbfsVehicle
import pytest

from custom_components.mobility_data.gbfs.area import (
    distances_in,
    nearest_m,
    vehicles_in,
    vehicles_in_any,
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


def test_nearest_m() -> None:
    """Test the distance to the closest vehicle, and none without vehicles."""
    near, far = _vehicle("near"), _vehicle("far", latitude=40.703)
    assert nearest_m(HOME, [far, near]) == pytest.approx(111.2, abs=0.1)
    assert nearest_m(HOME, []) is None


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
