"""Tests for the catalog search helpers."""

from collections.abc import AsyncGenerator, Callable
import csv
import io
import math
from typing import Any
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
    GtfsCandidate,
    async_find_gbfs_feeds,
    async_find_gtfs_feeds,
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


type CatalogOf = Callable[[list[dict[str, str]]], PublicCatalog]


@pytest.fixture
async def catalog_of(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> AsyncGenerator[CatalogOf]:
    """Return a maker of catalogs reading an export of the rows given.

    Each catalog's client is closed after the test: it times the release of
    the parsed export.
    """
    clients: list[MobilityFeedsClient] = []

    def catalog_of(rows: list[dict[str, str]]) -> PublicCatalog:
        text = io.StringIO()
        writer = csv.DictWriter(text, HEADER, restval="")
        writer.writeheader()
        writer.writerows(rows)
        aioclient_mock.get(CATALOG_URL, text=text.getvalue())
        clients.append(
            client := MobilityFeedsClient(session=async_get_clientsession(hass))
        )
        return client.public_catalog

    yield catalog_of
    for client in clients:
        await client.close()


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
    catalog_of: CatalogOf,
) -> None:
    """Test systems whose box overlaps, covers or lies within the circle's are found.

    Each once, even one whose box is the circle's, which matches both ways:
    those overlapping or covering the box first, then those inside it.
    """
    circle = Circle(latitude=40.7, longitude=-74.0, radius_m=5000)
    [box] = circle_boxes(circle)
    (_, north), (west, east) = box
    catalog = catalog_of(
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
    catalog_of: CatalogOf,
) -> None:
    """Test a system in both boxes of a circle across 180° is found once."""
    catalog = catalog_of(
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


HOME_CIRCLE = Circle(latitude=40.7, longitude=-74.0, radius_m=5000)
HOME_BOX = ((40.6, 40.8), (-74.1, -73.9))


def _gtfs_row(feed_id: str, box: Box = HOME_BOX, **cells: str) -> dict[str, str]:
    """Return an export row of an active GTFS feed covering a box."""
    (south, north), (west, east) = box
    return {
        "id": feed_id,
        "data_type": "gtfs",
        "provider": "Transit",
        "name": feed_id.title(),
        "urls.direct_download": f"https://{feed_id}.example.com/gtfs.zip",
        "urls.authentication_type": "0",
        "urls.latest": f"https://files.mobilitydatabase.org/{feed_id}/latest.zip",
        "location.bounding_box.minimum_latitude": repr(south),
        "location.bounding_box.maximum_latitude": repr(north),
        "location.bounding_box.minimum_longitude": repr(west),
        "location.bounding_box.maximum_longitude": repr(east),
        "status": "active",
        **cells,
    }


def _rt_row(feed_id: str, static_id: str, **cells: str) -> dict[str, str]:
    """Return an export row of a service alerts feed of a GTFS feed."""
    return {
        "id": feed_id,
        "data_type": "gtfs_rt",
        "entity_type": "sa",
        "provider": "Transit",
        "static_reference": static_id,
        "urls.direct_download": f"https://{feed_id}.example.com/alerts.pb",
        "urls.authentication_type": "0",
        **cells,
    }


def _gtfs(feed_id: str, name: str = "", **fields: Any) -> GtfsCandidate:
    return GtfsCandidate(
        feed_id=feed_id,
        name=name or f"Transit – {feed_id.title()}",
        large_region=fields.get("large_region", False),
        needs_api_key=fields.get("needs_api_key", False),
        api_key_url=fields.get("api_key_url"),
    )


async def test_find_gtfs_filters(catalog_of: CatalogOf) -> None:
    """Test inactive and replaced schedules, and those without a hosted copy, are left out.

    A feed without a status, and one whose redirect has no target, stay. The
    schedule is built from the catalog's hosted copy, so the producer's URL
    and whether it needs authentication don't matter.
    """
    catalog = catalog_of(
        [
            _gtfs_row("active"),
            _gtfs_row("deprecated", status="deprecated"),
            _gtfs_row("unstated", status=""),
            _gtfs_row("no_latest", **{"urls.latest": ""}),
            _gtfs_row("no_url", **{"urls.direct_download": ""}),
            _gtfs_row("keyed", **{"urls.authentication_type": "1"}),
            _gtfs_row("replaced", **{"redirect.id": "active"}),
            _gtfs_row("unredirected", **{"redirect.comment": "Moved, no target"}),
        ],
    )
    assert await async_find_gtfs_feeds(catalog, HOME_CIRCLE) == [
        _gtfs("active"),
        _gtfs("keyed"),
        _gtfs("no_url"),
        _gtfs("unredirected"),
        _gtfs("unstated"),
    ]


async def test_find_gtfs_names(catalog_of: CatalogOf) -> None:
    """Test a feed is named by provider and feed name, either alone, else its id."""
    catalog = catalog_of(
        [
            _gtfs_row("both", provider="Metro", name="Buses"),
            _gtfs_row("provider", provider="Metro", name=""),
            _gtfs_row("name", provider="", name="Buses"),
            _gtfs_row("neither", provider="", name=""),
        ],
    )
    assert [
        candidate.name
        for candidate in await async_find_gtfs_feeds(catalog, HOME_CIRCLE)
    ] == ["Metro – Buses", "Metro", "Buses", "neither"]


async def test_find_gtfs_large_regions(catalog_of: CatalogOf) -> None:
    """Test a feed whose box has a diagonal over 200 km covers a large region."""
    catalog = catalog_of(
        [
            # About 240 km corner to corner.
            _gtfs_row("state", ((40.0, 41.5), (-75.0, -73.0))),
            # About 150 km corner to corner.
            _gtfs_row("region", ((40.2, 41.2), (-74.6, -73.4))),
            _gtfs_row("city"),
            # Across the antimeridian, read as a box spanning the globe.
            _gtfs_row("islands", ((40.0, 41.0), (-179.9, 179.9))),
        ],
    )
    assert {
        candidate.feed_id: candidate.large_region
        for candidate in await async_find_gtfs_feeds(catalog, HOME_CIRCLE)
    } == {"state": True, "region": False, "city": False, "islands": True}


async def test_find_gtfs_api_keys(catalog_of: CatalogOf) -> None:
    """Test a feed needs an API key when a realtime feed of it takes one.

    Its page is the first such feed's that names a web page. A realtime feed
    that can't say where a key goes, or that the library never fetches
    (no entity type it knows, no URL, or one the catalog no longer
    maintains: deprecated or redirected), needs none.
    """
    keyed = {
        "urls.authentication_type": "1",
        "urls.api_key_parameter_name": "key",
    }
    catalog = catalog_of(
        [
            _gtfs_row("free"),
            _gtfs_row("keyed"),
            _gtfs_row("header"),
            _gtfs_row("nameless"),
            _gtfs_row("typeless"),
            _gtfs_row("unknown"),
            _gtfs_row("urlless"),
            _gtfs_row("dead"),
            _rt_row("free-rt", "free"),
            _rt_row("deprecated-rt", "dead", **keyed, status="deprecated"),
            _rt_row("replaced-rt", "dead", **keyed, **{"redirect.id": "free-rt"}),
            _rt_row("keyed-rt", "keyed", **keyed),
            _rt_row(
                "keyed-rt-2",
                "keyed",
                **keyed,
                **{"urls.authentication_info": "javascript:alert(1)"},
            ),
            _rt_row(
                "keyed-rt-3",
                "keyed",
                **keyed,
                **{"urls.authentication_info": "https://keyed.example.com/keys"},
            ),
            _rt_row(
                "header-rt",
                "header",
                **{
                    "urls.authentication_type": "2",
                    "urls.api_key_parameter_name": "X-Key",
                },
            ),
            _rt_row("nameless-rt", "nameless", **{"urls.authentication_type": "1"}),
            _rt_row("typeless-rt", "typeless", **keyed, entity_type=""),
            _rt_row("unknown-rt", "unknown", **keyed, entity_type="xx"),
            _rt_row("urlless-rt", "urlless", **keyed, **{"urls.direct_download": ""}),
        ],
    )
    assert await async_find_gtfs_feeds(catalog, HOME_CIRCLE) == [
        _gtfs("dead"),
        _gtfs("free"),
        _gtfs("header", needs_api_key=True),
        _gtfs(
            "keyed", needs_api_key=True, api_key_url="https://keyed.example.com/keys"
        ),
        _gtfs("nameless"),
        _gtfs("typeless"),
        _gtfs("unknown"),
        _gtfs("urlless"),
    ]


async def test_find_gtfs_reads_every_page(catalog_of: CatalogOf) -> None:
    """Test a search finds every feed even past the catalog's largest pages."""
    catalog = catalog_of(
        [_gtfs_row(f"feed-{index}") for index in range(2501)]
        + [_rt_row(f"rt-{index}", f"feed-{index}") for index in range(1000)]
        + [
            _rt_row(
                "rt-last",
                "feed-2500",
                **{
                    "urls.authentication_type": "1",
                    "urls.api_key_parameter_name": "key",
                },
            )
        ],
    )
    found = await async_find_gtfs_feeds(catalog, HOME_CIRCLE)
    assert len(found) == 2501
    assert [candidate.feed_id for candidate in found if candidate.needs_api_key] == [
        "feed-2500"
    ]


async def test_find_gtfs_finds_nothing(catalog_of: CatalogOf) -> None:
    """Test a search finding no GTFS feed returns none."""
    catalog = catalog_of([_gtfs_row("far", ((51.4, 51.6), (-0.2, 0.1)))])
    assert await async_find_gtfs_feeds(catalog, HOME_CIRCLE) == []


def test_gtfs_candidate_labels() -> None:
    """Test GTFS feeds are labelled by name, with the feed id where names repeat."""
    assert candidate_labels(
        [_gtfs("a", "Metro – Buses"), _gtfs("b", "Metro"), _gtfs("c", "Metro")]
    ) == {"a": "Metro – Buses", "b": "Metro (b)", "c": "Metro (c)"}
