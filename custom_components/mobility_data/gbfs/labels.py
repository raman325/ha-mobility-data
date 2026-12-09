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


def _has_letter(text: str) -> bool:
    """Return whether the text has a letter, in any script."""
    return any(char.isalpha() for char in text)


def short_address(station: GbfsStation) -> str | None:
    """Return the street part of the address, on one line.

    The part before the first comma. When that part is the station's
    published post code it is dropped and the next part is the street;
    when it has no letter it is a house number, joined to the next part
    ("12, rue de Rivoli" gives "12 rue de Rivoli"). Left out when the
    street has no letter, or when the street (with or without its number)
    repeats the shown name or one of the name's own comma parts: the name
    already says where the station is.
    """
    if station.address is None:
        return None
    parts = [_one_line(part) for part in station.address.split(",")[:2]]
    post_code = _one_line(station.post_code or "").casefold()
    number = ""
    if post_code and parts[0].casefold() == post_code:
        parts = parts[1:]
    elif not _has_letter(parts[0]):
        number, parts = parts[0], parts[1:]
    if not parts or not _has_letter(street := parts[0]):
        return None
    result = f"{number} {street}" if number else street
    name = display_name(station).casefold()
    repeats = {name, *(part.strip() for part in name.split(","))}
    if street.casefold() in repeats or result.casefold() in repeats:
        return None
    return result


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
