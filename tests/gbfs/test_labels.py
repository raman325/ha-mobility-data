"""Tests for the GBFS station labels."""

from aiomobilitydatabase.feeds import GbfsStation
import pytest

from custom_components.mobility_data.gbfs.labels import (
    bearing,
    compass_point,
    display_name,
    short_address,
    station_label,
    station_title,
)


def _station(
    *,
    name: str | None = "DDOT Pin 158",
    address: str | None = None,
    post_code: str | None = None,
    station_id: str = "pin-158",
) -> GbfsStation:
    """Return a station with only the fields labels read."""
    return GbfsStation(
        id=station_id,
        name=name,
        latitude=None,
        longitude=None,
        short_name=None,
        capacity=None,
        bikes_available=None,
        docks_available=None,
        bikes_disabled=None,
        docks_disabled=None,
        is_installed=None,
        is_renting=None,
        is_returning=None,
        is_virtual_station=None,
        last_reported=None,
        address=address,
        cross_street=None,
        post_code=post_code,
        region_id=None,
        vehicle_types_available=None,
        rental_uris=None,
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("DDOT Pin 158", "DDOT Pin 158"),
        (" Dock A ", "Dock A"),
        ("Dock\n  A", "Dock A"),
        (None, "pin-158"),
        ("", "pin-158"),
        ("   ", "pin-158"),
    ],
)
def test_display_name(name: str | None, expected: str) -> None:
    """The name on one line; a blank or missing one falls back to the id."""
    assert display_name(_station(name=name)) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("1400 K St NW, Washington, DC 20005", "1400 K St NW"),
        ("  1400 K St NW  ", "1400 K St NW"),
        ("1400 K St NW\nWashington, DC", "1400 K St NW Washington"),
        ("Rue de Rivoli", "Rue de Rivoli"),
        ("東京都千代田区", "東京都千代田区"),
        (None, None),
        ("", None),
        ("   ", None),
        ("93622", None),
        ("#12", None),
        # A first part without a letter is a house number, joined to the next.
        ("12, rue de Rivoli, 75001 Paris", "12 rue de Rivoli"),
        ("12-14, Main St", "12-14 Main St"),
        ("93622, Fresno", "93622 Fresno"),
        (", Washington", "Washington"),
        ("12", None),
        # The next part is never skipped, even when empty.
        ("12,, rue de Rivoli", None),
        # Shapes seen in real feeds that carry no street.
        (", ", None),
        ("34.766744 32.078238", None),
        # Only the first two parts: later ones are city, region, post code.
        ("12, 34, Main St", None),
        # A first part repeating the name means no address: the name says
        # where the station is, and the next part isn't tried.
        ("ddot pin 158, 1400 K St NW", None),
        ("DDOT Pin 158", None),
    ],
)
def test_short_address(address: str | None, expected: str | None) -> None:
    """The street: the first part, a house number joined to the next part."""
    assert short_address(_station(address=address)) == expected


def test_the_post_code_is_dropped_before_the_name_is_compared() -> None:
    """A station named after its post code keeps the street after it.

    The post code is dropped first, so the next part is the street, and it
    doesn't repeat the name.
    """
    station = _station(
        name="SW1A 1AA", address="SW1A 1AA, London", post_code="SW1A 1AA"
    )
    assert station_title(station) == "SW1A 1AA · London"


@pytest.mark.parametrize(
    ("address", "post_code", "expected"),
    [
        ("93622, Fresno", "93622", "Fresno"),
        ("93622, Fresno", " 93622 ", "Fresno"),
        ("12, rue de Rivoli, 75001 Paris", "75001", "12 rue de Rivoli"),
        ("93622", "93622", None),
        # A post code with letters is no street either.
        ("SW1A 1AA, London", "SW1A 1AA", "London"),
        ("SW1A 1AA", "sw1a 1aa", None),
    ],
)
def test_short_address_drops_the_post_code(
    address: str, post_code: str, expected: str | None
) -> None:
    """A first part that is the published post code is dropped."""
    station = _station(address=address, post_code=post_code)
    assert short_address(station) == expected


@pytest.mark.parametrize(
    ("name", "address", "title"),
    [
        pytest.param(
            "Union Station",
            "Union Station, 50 Massachusetts Ave NE, Washington",
            "Union Station",
            id="address starts with the name",
        ),
        pytest.param(
            "Union Station",
            "50, Union Station, Washington",
            "Union Station",
            id="the part after a house number repeats the name",
        ),
        pytest.param(
            "535 N9",
            "535, N9, 1080 Molenbeek-Saint-Jean, Belgium",
            "535 N9",
            id="the street with its house number repeats the name",
        ),
        pytest.param(
            "200 Park Ave, New York",
            "200 Park Ave, New York, NY",
            "200 Park Ave, New York",
            id="name copied from the address",
        ),
        pytest.param(
            "200 Park Ave , New York",
            "200 Park Ave, New York, NY",
            "200 Park Ave , New York",
            id="spaces around the name's comma don't count",
        ),
        pytest.param(
            "Straße 1",
            "STRASSE 1",
            "Straße 1",
            id="casefold, not lower: ß folds to ss",
        ),
        pytest.param(
            "200 park ave,  Midtown",
            "200 Park Ave, New York, NY",
            "200 park ave, Midtown",
            id="one of the name's parts repeated",
        ),
    ],
)
def test_short_address_against_the_name(name: str, address: str, title: str) -> None:
    """A street repeating the name, or one of its comma parts, is left out."""
    assert station_title(_station(name=name, address=address)) == title


def test_short_address_compares_with_the_shown_name() -> None:
    """A nameless station shows its id, so an address equal to it adds nothing."""
    assert short_address(_station(name=None, address="PIN-158")) is None


@pytest.mark.parametrize(
    ("degrees", "point"),
    [
        (0, "N"),
        (22.49, "N"),
        (22.5, "NE"),
        (45, "NE"),
        (67.5, "E"),
        (90, "E"),
        (112.5, "SE"),
        (135, "SE"),
        (157.5, "S"),
        (180, "S"),
        (202.5, "SW"),
        (225, "SW"),
        (247.5, "W"),
        (270, "W"),
        (292.5, "NW"),
        (315, "NW"),
        (337.49, "NW"),
        (337.5, "N"),
        (359.99, "N"),
        (360, "N"),
        (-45, "NW"),
        (405, "NE"),
    ],
)
def test_compass_point(degrees: float, point: str) -> None:
    """Eight points; a boundary belongs to the next point clockwise."""
    assert compass_point(degrees) == point


@pytest.mark.parametrize(
    ("latitude", "longitude", "expected"),
    [
        (41.0, -74.0, 0.0),
        (40.0, -74.0, 180.0),
        (40.7, -73.0, 89.67),
        (40.7, -75.0, 270.33),
        (40.71, -74.01, 322.84),
    ],
)
def test_bearing(latitude: float, longitude: float, expected: float) -> None:
    """The initial great-circle bearing from the first point, in [0, 360)."""
    result = bearing(40.7, -74.0, latitude, longitude)
    assert result == pytest.approx(expected, abs=0.01)
    assert 0 <= result < 360


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ((10.0, 179.9), (10.0, -179.9), 89.98),
        ((10.0, -179.9), (10.0, 179.9), 270.02),
    ],
)
def test_bearing_across_the_antimeridian(
    start: tuple[float, float], end: tuple[float, float], expected: float
) -> None:
    """The short way round: east across 180 degrees is east, not west."""
    assert bearing(*start, *end) == pytest.approx(expected, abs=0.01)


def test_bearing_never_reaches_360() -> None:
    """A hair west of due north is 0, not 360: -1e-17 % 360 is 360.0."""
    assert bearing(0.0, 0.0, 1.0, -1e-17) == 0.0


@pytest.mark.parametrize(
    ("name", "address", "distance_text", "direction", "title", "label"),
    [
        pytest.param(
            "DDOT Pin 158",
            "1400 K St NW, Washington, DC 20005",
            "0.3 mi",
            "NE",
            "DDOT Pin 158 · 1400 K St NW",
            "DDOT Pin 158 · 1400 K St NW (0.3 mi NE)",
            id="address and position",
        ),
        pytest.param(
            "Dupont Circle",
            None,
            "0.2 mi",
            "W",
            "Dupont Circle",
            "Dupont Circle (0.2 mi W)",
            id="position only",
        ),
        pytest.param(
            "DDOT Pin 158",
            "1400 K St NW",
            None,
            None,
            "DDOT Pin 158 · 1400 K St NW",
            "DDOT Pin 158 · 1400 K St NW",
            id="address only",
        ),
        pytest.param(
            "DDOT Pin 158",
            None,
            None,
            None,
            "DDOT Pin 158",
            "DDOT Pin 158",
            id="neither",
        ),
        pytest.param(
            "Home Dock",
            None,
            "0.0 km",
            None,
            "Home Dock",
            "Home Dock (0.0 km)",
            id="at home",
        ),
    ],
)
def test_title_and_label(
    name: str,
    address: str | None,
    distance_text: str | None,
    direction: str | None,
    title: str,
    label: str,
) -> None:
    """The title is name and address; the label adds distance and direction."""
    station = _station(name=name, address=address)
    assert station_title(station) == title
    assert station_label(station, distance_text, direction) == label
