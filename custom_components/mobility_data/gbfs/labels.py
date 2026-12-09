"""Labels of GBFS stations, readable when station names are codes."""

import math

from aiomobilitydatabase.feeds import GbfsStation

SEPARATOR = " · "
_POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _one_line(text: str) -> str:
    """Return the text on one line: each run of whitespace becomes a space."""
    return " ".join(text.split())


def display_name(station: GbfsStation) -> str:
    """Return the station's name on one line, or its id when it is blank."""
    return _one_line(station.name or "") or station.id


def short_address(station: GbfsStation) -> str | None:
    """Return the address up to its first comma, on one line, when it says something.

    Left out when there is none, when that part has no letter (a bare
    post code), or when it repeats the shown name or the name's own part
    before its first comma (a name copied from the address).
    """
    if station.address is None:
        return None
    first = _one_line(station.address.split(",", 1)[0])
    if not any(char.isalpha() for char in first):
        return None
    name = display_name(station).casefold()
    if first.casefold() in (name, name.split(",", 1)[0].strip()):
        return None
    return first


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


def station_title(station: GbfsStation) -> str:
    """Return the station's name and short address."""
    name = display_name(station)
    address = short_address(station)
    return name if address is None else f"{name}{SEPARATOR}{address}"


def station_label(
    station: GbfsStation, distance_text: str | None, direction: str | None
) -> str:
    """Return the title, then the distance and direction from home if known."""
    title = station_title(station)
    if distance_text is None:
        return title
    if direction is None:
        return f"{title} ({distance_text})"
    return f"{title} ({distance_text} {direction})"
