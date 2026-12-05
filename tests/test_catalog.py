"""Tests for the catalog search helpers."""

import math
from unittest.mock import AsyncMock, call

from aiomobilitydatabase import BoundingFilterMethod, SourceInfo
from aiomobilitydatabase.feeds import Circle, PublicCatalog, PublicGbfsFeed
import pytest

from custom_components.mobility_data.catalog import (
    GbfsCandidate,
    async_find_gbfs_feeds,
    circle_boxes,
)

KM_PER_DEGREE = 111.32


def _feed(
    feed_id: str,
    *,
    provider: str | None = "Bikes",
    url: str | None = "https://bikes.example.com/gbfs.json",
    authentication_type: int | None = 0,
) -> PublicGbfsFeed:
    return PublicGbfsFeed(
        id=feed_id,
        provider=provider,
        feed_contact_email=None,
        source_info=SourceInfo(
            producer_url=url, authentication_type=authentication_type
        ),
        redirects=(),
        bounding_box=None,
        bounding_box_generated_at=None,
    )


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


async def test_find_queries_each_box_partially_enclosed() -> None:
    """Test the catalog is asked for systems overlapping each box."""
    catalog = AsyncMock(spec=PublicCatalog)
    catalog.get_gbfs_feeds.return_value = []
    circle = Circle(latitude=0.0, longitude=179.99, radius_m=5000)
    await async_find_gbfs_feeds(catalog, circle)
    assert catalog.get_gbfs_feeds.await_args_list == [
        call(
            limit=0,
            dataset_latitudes=latitudes,
            dataset_longitudes=longitudes,
            bounding_filter_method=BoundingFilterMethod.PARTIALLY_ENCLOSED,
        )
        for latitudes, longitudes in circle_boxes(circle)
    ]


async def test_find_filters_and_merges() -> None:
    """Test systems without a URL or needing a key are left out, each once."""
    catalog = AsyncMock(spec=PublicCatalog)
    catalog.get_gbfs_feeds.side_effect = [
        [
            _feed("a", provider="A Bikes"),
            _feed("keyed", authentication_type=1),
            _feed("no_url", url=None),
            _feed("unstated", provider=None, authentication_type=None),
        ],
        [_feed("a", provider="A Bikes"), _feed("b", provider="B Bikes")],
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
            feed_id="b", name="B Bikes", url="https://bikes.example.com/gbfs.json"
        ),
    ]
