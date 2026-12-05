"""Tests for the GBFS area helpers."""

from typing import Any

from aiomobilitydatabase.feeds import Circle, GbfsVehicle
import pytest

from custom_components.mobility_data.gbfs.area import nearest_m, vehicles_in

HOME = Circle(latitude=40.7, longitude=-74.0, radius_m=500)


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
    assert [vehicle.id for vehicle in vehicles_in(HOME, vehicles)] == ["free"]


def test_nearest_m() -> None:
    """Test the distance to the closest vehicle, and none without vehicles."""
    near, far = _vehicle("near"), _vehicle("far", latitude=40.703)
    assert nearest_m(HOME, [far, near]) == pytest.approx(111.2, abs=0.1)
    assert nearest_m(HOME, []) is None
