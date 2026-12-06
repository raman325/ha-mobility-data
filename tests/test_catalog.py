"""Tests for the catalog search helpers."""

import csv
import io
import math
from unittest.mock import AsyncMock

from aiomobilitydatabase import Redirect, SourceInfo
from aiomobilitydatabase.feeds import (
    Circle,
    MobilityFeedsClient,
    PublicCatalog,
    PublicGbfsFeed,
)
import pytest
from pytest_homeassistant.common import load_fixture
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.catalog import (
    Box,
    GbfsCandidate,
    async_find_gbfs_feeds,
    candidate_labels,
    circle_boxes,
)
from custom_components.mobility_data.const import DOMAIN

from . import CATALOG_URL

KM_PER_DEGREE = 111.32
HEADER = load_fixture("feeds_v2.csv", DOMAIN).splitlines()[0].split(",")


def _feed(
    feed_id: str,
    *,
    provider: str | None = "Bikes",
    url: str | None = "https://bikes.example.com/gbfs.json",
    authentication_type: int | None = 0,
    redirects: tuple[Redirect, ...] = (),
) -> PublicGbfsFeed:
    return PublicGbfsFeed(
        id=feed_id,
        provider=provider,
        feed_contact_email=None,
        source_info=SourceInfo(
            producer_url=url, authentication_type=authentication_type
        ),
        redirects=redirects,
        bounding_box=None,
        bounding_box_generated_at=None,
    )


def _box_row(feed_id: str, box: Box) -> dict[str, str]:
    """Return an export row of a GBFS system covering a box."""
    (south, north), (west, east) = box
    return {
        "id": feed_id,
        "data_type": "gbfs",
        "provider": "Bikes",
        "urls.direct_download": f"https://{feed_id}.example.com/gbfs.json",
        "urls.authentication_type": "0",
        "location.bounding_box.minimum_latitude": repr(south),
        "location.bounding_box.maximum_latitude": repr(north),
        "location.bounding_box.minimum_longitude": repr(west),
        "location.bounding_box.maximum_longitude": repr(east),
    }


def _catalog(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, rows: list[dict[str, str]]
) -> PublicCatalog:
    """Return a catalog reading an export of these rows."""
    text = io.StringIO()
    writer = csv.DictWriter(text, HEADER, restval="")
    writer.writeheader()
    writer.writerows(rows)
    aioclient_mock.get(CATALOG_URL, text=text.getvalue())
    return MobilityFeedsClient(session=async_get_clientsession(hass)).public_catalog


def test_box_around_a_circle() -> None:
    """Test a circle's box spans its radius in each direction."""
    [((south, north), (west, east))] = circle_boxes(
        Circle(latitude=40.7, longitude=-74.0, radius_m=5000)
    )
    lon_delta = 5 / (KM_PER_DEGREE * math.cos(math.radians(40.7)))
    assert (south, north) == pytest.approx(
        (40.7 - 5 / KM_PER_DEGREE, 40.7 + 5 / KM_PER_DEGREE)
    )
    assert (west, east) == pytest.approx((-74.0 - lon_delta, -74.0 + lon_delta))


@pytest.mark.parametrize(
    ("latitude", "latitudes"),
    [
        (89.99, (89.99 - 5 / KM_PER_DEGREE, 90.0)),
        (-89.99, (-90.0, -89.99 + 5 / KM_PER_DEGREE)),
    ],
    ids=["north_pole", "south_pole"],
)
def test_box_reaching_a_pole_takes_every_longitude(
    latitude: float, latitudes: tuple[float, float]
) -> None:
    """Test a box reaching a pole is clamped and spans every longitude."""
    [(south_north, west_east)] = circle_boxes(
        Circle(latitude=latitude, longitude=10.0, radius_m=5000)
    )
    assert south_north == pytest.approx(latitudes)
    assert west_east == (-180.0, 180.0)


@pytest.mark.parametrize(
    ("longitude", "west_box", "east_box"),
    [
        (
            179.99,
            (179.99 - 5 / KM_PER_DEGREE, 180.0),
            (-180.0, 179.99 + 5 / KM_PER_DEGREE - 360),
        ),
        (
            -179.99,
            (-179.99 - 5 / KM_PER_DEGREE + 360, 180.0),
            (-180.0, -179.99 + 5 / KM_PER_DEGREE),
        ),
    ],
    ids=["east_of_the_meridian", "west_of_the_meridian"],
)
def test_box_across_the_antimeridian_is_split(
    longitude: float, west_box: tuple[float, float], east_box: tuple[float, float]
) -> None:
    """Test a box crossing 180° becomes one box on each side of it."""
    [(lat_a, lon_a), (lat_b, lon_b)] = circle_boxes(
        Circle(latitude=0.0, longitude=longitude, radius_m=5000)
    )
    assert lat_a == lat_b
    assert lon_a == pytest.approx(west_box)
    assert lon_b == pytest.approx(east_box)


async def test_find_systems_overlapping_or_inside_the_circle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test systems whose box overlaps, covers or lies within the circle's are found.

    Each once, even one whose box is the circle's, which matches both ways:
    those overlapping or covering the box first, then those inside it.
    """
    circle = Circle(latitude=40.7, longitude=-74.0, radius_m=5000)
    [box] = circle_boxes(circle)
    (_, north), (west, east) = box
    catalog = _catalog(
        hass,
        aioclient_mock,
        [
            _box_row("covering", ((40.0, 41.0), (-75.0, -73.0))),
            _box_row("equal", box),
            _box_row("inside", ((40.69, 40.71), (-74.01, -73.99))),
            _box_row("outside", ((51.4, 51.6), (-0.2, 0.1))),
            _box_row("overlapping", ((north - 0.01, north + 0.5), (west, east))),
            _box_row("touching", ((north, north + 0.5), (west, east))),
        ],
    )
    found = await async_find_gbfs_feeds(catalog, circle)
    assert [candidate.feed_id for candidate in found] == [
        "covering",
        "equal",
        "overlapping",
        "inside",
    ]


async def test_find_across_the_antimeridian_lists_a_system_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a system in both boxes of a circle across 180° is found once."""
    catalog = _catalog(
        hass,
        aioclient_mock,
        [
            _box_row("east", ((-1.0, 1.0), (-180.0, -179.0))),
            _box_row("spanning", ((-1.0, 1.0), (-180.0, 180.0))),
            _box_row("west", ((-1.0, 1.0), (179.0, 180.0))),
        ],
    )
    found = await async_find_gbfs_feeds(
        catalog, Circle(latitude=0.0, longitude=179.99, radius_m=5000)
    )
    assert [candidate.feed_id for candidate in found] == ["spanning", "west", "east"]


async def test_find_filters() -> None:
    """Test systems without a URL, needing a key or replaced are left out.

    A redirect without a target replaces nothing.
    """
    catalog = AsyncMock(spec=PublicCatalog)
    catalog.get_gbfs_feeds.return_value = [
        _feed("a", provider="A Bikes"),
        _feed("keyed", authentication_type=1),
        _feed("no_url", url=None),
        _feed("unstated", provider=None, authentication_type=None),
        _feed("replaced", redirects=(Redirect(target_id="b"),)),
        _feed(
            "unredirected",
            provider="U Bikes",
            redirects=(Redirect(target_id=None, comment="Moved, no target"),),
        ),
        _feed("b", provider="B Bikes"),
    ]
    found = await async_find_gbfs_feeds(
        catalog, Circle(latitude=0.0, longitude=179.99, radius_m=5000)
    )
    assert found == [
        GbfsCandidate(
            feed_id="a", name="A Bikes", url="https://bikes.example.com/gbfs.json"
        ),
        GbfsCandidate(
            feed_id="unstated",
            name="unstated",
            url="https://bikes.example.com/gbfs.json",
        ),
        GbfsCandidate(
            feed_id="unredirected",
            name="U Bikes",
            url="https://bikes.example.com/gbfs.json",
        ),
        GbfsCandidate(
            feed_id="b", name="B Bikes", url="https://bikes.example.com/gbfs.json"
        ),
    ]


def test_candidate_labels() -> None:
    """Test candidates are labelled by name, with the feed id where names repeat."""
    url = "https://bikes.example.com/gbfs.json"
    candidates = [
        GbfsCandidate(feed_id="a", name="A Bikes", url=url),
        GbfsCandidate(feed_id="s1", name="Scooters", url=url),
        GbfsCandidate(feed_id="s2", name="Scooters", url=url),
    ]
    assert candidate_labels(candidates) == {
        "a": "A Bikes",
        "s1": "Scooters (s1)",
        "s2": "Scooters (s2)",
    }
