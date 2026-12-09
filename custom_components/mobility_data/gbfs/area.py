"""Free-floating vehicles inside area subentries' circles."""

from collections.abc import Iterable, Sequence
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


def distances_in(
    circle: Circle, vehicles: Iterable[GbfsVehicle], now: datetime
) -> list[tuple[GbfsVehicle, float]]:
    """Return the vehicles :func:`vehicles_in` counts, each with its distance.

    The distance is from the circle's center, in meters. Listed in feed order.
    """
    distances = []
    for vehicle in vehicles_in(circle, vehicles, now):
        # vehicles_in keeps only vehicles with a position.
        assert vehicle.latitude is not None and vehicle.longitude is not None
        distances.append(
            (
                vehicle,
                great_circle_m(
                    circle.latitude,
                    circle.longitude,
                    vehicle.latitude,
                    vehicle.longitude,
                ),
            )
        )
    return distances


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


def vehicles_in_any(
    circles: Iterable[Circle], vehicles: Sequence[GbfsVehicle], now: datetime
) -> dict[str, tuple[GbfsVehicle, float]]:
    """Return the vehicles inside any circle, each with its nearest center's distance.

    The same vehicles :func:`vehicles_in` counts, keyed by vehicle ID: a
    vehicle inside several circles is listed once, with the distance in
    meters to the nearest of their centers. Vehicle IDs are unique by the
    spec; should two vehicles share one, the nearer is kept, or the first
    listed when equally near.

    Listed in the order the circles first take them in: the first circle's
    vehicles in feed order, then each later circle's vehicles not listed yet.
    """
    nearest: dict[str, tuple[GbfsVehicle, float]] = {}
    for circle in circles:
        for vehicle, distance in distances_in(circle, vehicles, now):
            if (kept := nearest.get(vehicle.id)) is None or distance < kept[1]:
                nearest[vehicle.id] = (vehicle, distance)
    return nearest
