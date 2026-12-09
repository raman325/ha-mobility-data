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
    """Return the street part of the address, on one line.

    The first of the address's first two comma parts that has a letter
    (not a bare post code or house number) and doesn't repeat the shown
    name or one of the name's own comma parts. Later parts are the city,
    region and post code, which don't tell nearby stations apart.
    """
    if station.address is None:
        return None
    name = display_name(station).casefold()
    repeats = {name, *(part.strip() for part in name.split(","))}
    for part in station.address.split(",")[:2]:
        text = _one_line(part)
        if any(char.isalpha() for char in text) and text.casefold() not in repeats:
            return text
    return None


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
