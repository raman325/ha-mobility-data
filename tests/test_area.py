"""Tests for the GBFS area helpers."""

from types import MappingProxyType
from typing import Any

from aiomobilitydatabase.feeds import Circle, GbfsVehicle
import pytest

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from custom_components.transit.area import area_circle, nearest_m, vehicles_in
from custom_components.transit.const import SUBENTRY_TYPE_AREA

HOME = Circle(latitude=40.7, longitude=-74.0, radius_m=500)


def _subentry(data: dict[str, Any]) -> ConfigSubentry:
    return ConfigSubentry(
        data=MappingProxyType(data),
        subentry_type=SUBENTRY_TYPE_AREA,
        title="Area",
        unique_id="area",
    )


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


async def test_location_area_circle(hass: HomeAssistant) -> None:
    """Test a location area is the circle it stores."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
    assert area_circle(hass, subentry) == HOME


async def test_location_area_without_a_radius(hass: HomeAssistant) -> None:
    """Test a stored circle with no positive radius is no circle."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 0})
    assert area_circle(hass, subentry) is None


async def test_zone_area_circle(hass: HomeAssistant) -> None:
    """Test a zone area is the zone's current circle."""
    hass.states.async_set(
        "zone.work",
        "0",
        {
            EntityStateAttribute.LATITUDE: 40.7,
            EntityStateAttribute.LONGITUDE: -74.0,
            ZoneEntityStateAttribute.RADIUS: 500,
        },
    )
    assert area_circle(hass, _subentry({CONF_ZONE: "zone.work"})) == HOME


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="zone_removed"),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
            },
            id="no_radius",
        ),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
                ZoneEntityStateAttribute.RADIUS: None,
            },
            id="none_radius",
        ),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
                ZoneEntityStateAttribute.RADIUS: 0,
            },
            id="zero_radius",
        ),
    ],
)
async def test_zone_area_without_a_circle(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a missing or incomplete zone has no circle."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    assert area_circle(hass, _subentry({CONF_ZONE: "zone.work"})) is None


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
