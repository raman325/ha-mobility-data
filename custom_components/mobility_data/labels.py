"""Labels of stations listed by distance from a point, for both feed types."""

import math

from homeassistant.const import UnitOfLength
from homeassistant.util.unit_system import UnitSystem

SEPARATOR = " · "
_POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def bearing(
    latitude1: float, longitude1: float, latitude2: float, longitude2: float
) -> float:
    """Return the initial great-circle bearing in degrees, in [0, 360)."""
    phi1 = math.radians(latitude1)
    phi2 = math.radians(latitude2)
    delta = math.radians(longitude2 - longitude1)
    degrees = math.degrees(
        math.atan2(
            math.sin(delta) * math.cos(phi2),
            math.cos(phi1) * math.sin(phi2)
            - math.sin(phi1) * math.cos(phi2) * math.cos(delta),
        )
    )
    # A tiny negative angle modulo 360 rounds up to 360.0.
    return degrees % 360 % 360


def compass_point(degrees: float) -> str:
    """Return one of eight compass points for a bearing.

    A boundary (22.5, 67.5, ...) belongs to the next point clockwise.
    Floor division, not round(): round() sends halves to even.
    """
    return _POINTS[int((degrees % 360 + 22.5) // 45) % 8]


def distance_and_direction(
    units: UnitSystem, meters: float, degrees: float
) -> tuple[str, str | None]:
    """Return a distance in the unit system, to a tenth, and its compass point.

    No compass point when the distance shows as 0.0: so close, the bearing
    means nothing (it would read N).
    """
    shown = f"{units.length(meters, UnitOfLength.METERS):.1f}"
    return (
        f"{shown} {units.length_unit}",
        None if shown == "0.0" else compass_point(degrees),
    )


def with_distance(title: str, distance_text: str | None, direction: str | None) -> str:
    """Return the title, then the distance and direction if known."""
    if distance_text is None:
        return title
    if direction is None:
        return f"{title} ({distance_text})"
    return f"{title} ({distance_text} {direction})"
