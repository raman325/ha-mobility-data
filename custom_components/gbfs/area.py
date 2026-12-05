"""Free-floating vehicles inside an area subentry's circle."""

from collections.abc import Iterable

from aiomobilitydatabase.feeds import Circle, GbfsVehicle
from aiomobilitydatabase.feeds.geo import great_circle_m, in_circle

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


def area_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the area's circle now.

    None when its zone is gone or incomplete, or when the radius isn't positive.
    """
    if (zone_id := subentry.data.get(CONF_ZONE)) is None:
        circle = Circle(
            latitude=subentry.data[CONF_LATITUDE],
            longitude=subentry.data[CONF_LONGITUDE],
            radius_m=subentry.data[CONF_RADIUS],
        )
    elif (state := hass.states.get(zone_id)) is None:
        return None
    else:
        try:
            circle = Circle(
                latitude=float(state.attributes[EntityStateAttribute.LATITUDE]),
                longitude=float(state.attributes[EntityStateAttribute.LONGITUDE]),
                radius_m=float(state.attributes[ZoneEntityStateAttribute.RADIUS]),
            )
        except KeyError, TypeError, ValueError:
            return None
    return circle if circle.radius_m > 0 else None


def vehicles_in(circle: Circle, vehicles: Iterable[GbfsVehicle]) -> list[GbfsVehicle]:
    """Return the free-floating vehicles inside the circle known to be rentable.

    Vehicles at a station are left out: the station's sensors count them. A
    vehicle whose reserved or disabled status is unknown isn't counted.
    """
    return [
        vehicle
        for vehicle in vehicles
        if vehicle.station_id is None
        and vehicle.is_reserved is False
        and vehicle.is_disabled is False
        and vehicle.latitude is not None
        and vehicle.longitude is not None
        and in_circle(circle, vehicle.latitude, vehicle.longitude)
    ]


def nearest_m(circle: Circle, vehicles: Iterable[GbfsVehicle]) -> float | None:
    """Return the distance in meters from the circle's center to the closest vehicle."""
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
