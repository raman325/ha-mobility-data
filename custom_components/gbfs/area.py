"""Free-floating vehicles inside an area subentry's circle."""

from collections.abc import Iterable, Sequence

from aiomobilitydatabase.feeds import Circle, GbfsVehicle
from aiomobilitydatabase.feeds.geo import great_circle_m, in_circle

from homeassistant.components.zone import ATTR_RADIUS
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
)
from homeassistant.core import HomeAssistant


def area_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the area's circle now; None when its zone is gone or incomplete."""
    if (zone_id := subentry.data.get(CONF_ZONE)) is None:
        return Circle(
            latitude=subentry.data[CONF_LATITUDE],
            longitude=subentry.data[CONF_LONGITUDE],
            radius_m=subentry.data[CONF_RADIUS],
        )
    if (state := hass.states.get(zone_id)) is None:
        return None
    try:
        return Circle(
            latitude=float(state.attributes[ATTR_LATITUDE]),
            longitude=float(state.attributes[ATTR_LONGITUDE]),
            radius_m=float(state.attributes[ATTR_RADIUS]),
        )
    except KeyError, TypeError, ValueError:
        return None


def vehicles_in(circle: Circle, vehicles: Iterable[GbfsVehicle]) -> list[GbfsVehicle]:
    """Return the free-floating vehicles inside the circle that can be rented.

    Vehicles at a station are left out: the station's sensors count them.
    """
    return [
        vehicle
        for vehicle in vehicles
        if vehicle.station_id is None
        and vehicle.is_reserved is not True
        and vehicle.is_disabled is not True
        and vehicle.latitude is not None
        and vehicle.longitude is not None
        and in_circle(circle, vehicle.latitude, vehicle.longitude)
    ]


def nearest_m(circle: Circle, vehicles: Sequence[GbfsVehicle]) -> float | None:
    """Return the distance in meters from the circle's center to the closest one."""
    return min(
        (
            great_circle_m(
                circle.latitude, circle.longitude, vehicle.latitude, vehicle.longitude
            )
            for vehicle in vehicles
            if vehicle.latitude is not None and vehicle.longitude is not None
        ),
        default=None,
    )
