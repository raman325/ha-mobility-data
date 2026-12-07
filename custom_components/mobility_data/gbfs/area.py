"""Free-floating vehicles inside an area subentry's circle."""

from collections.abc import Iterable
from datetime import datetime

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import GbfsVehicle, great_circle_m, in_circle


def vehicles_in(
    circle: Circle, vehicles: Iterable[GbfsVehicle], now: datetime
) -> list[GbfsVehicle]:
    """Return the free-floating vehicles inside the circle known to be rentable now.

    Vehicles at a station are left out: the station's sensors count them. A
    vehicle that is reserved, disabled or past its ``available_until`` isn't
    counted, nor one whose status is unknown (a flag left out, or an
    ``available_until`` that can't be read).
    """
    return [
        vehicle
        for vehicle in vehicles
        if vehicle.station_id is None
        and vehicle.is_available(now) is True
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
