"""Tests for the labels of stations listed by distance from a point."""

import pytest

from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from custom_components.mobility_data.labels import (
    bearing,
    compass_point,
    distance_and_direction,
    with_distance,
)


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
    ("units", "meters", "expected"),
    [
        (METRIC_SYSTEM, 1234, ("1.2 km", "NE")),
        (US_CUSTOMARY_SYSTEM, 483, ("0.3 mi", "NE")),
        (METRIC_SYSTEM, 49, ("0.0 km", None)),
        (METRIC_SYSTEM, 50, ("0.1 km", "NE")),
    ],
)
def test_distance_and_direction(
    units: UnitSystem, meters: float, expected: tuple[str, str | None]
) -> None:
    """A distance in the unit system, to a tenth; no direction at 0.0."""
    assert distance_and_direction(units, meters, 45) == expected


@pytest.mark.parametrize(
    ("distance_text", "direction", "label"),
    [
        (None, None, "Main St"),
        ("0.0 km", None, "Main St (0.0 km)"),
        ("0.3 mi", "NE", "Main St (0.3 mi NE)"),
    ],
)
def test_with_distance(
    distance_text: str | None, direction: str | None, label: str
) -> None:
    """The title, then the distance and direction when known."""
    assert with_distance("Main St", distance_text, direction) == label
