"""Tests for the catalog search helpers."""

from collections.abc import AsyncGenerator, Callable
import csv
import io
from typing import Any

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import MobilityFeedsClient, PublicCatalog
import pytest
from pytest_homeassistant.common import load_fixture
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.catalog import (
    GbfsCandidate,
    GtfsCandidate,
    async_find_gbfs_feeds,
    async_find_gtfs_feeds,
    candidate_labels,
)
from custom_components.mobility_data.const import DOMAIN

from . import CATALOG_URL

HEADER = load_fixture("feeds_v2.csv", DOMAIN).splitlines()[0].split(",")

# A box by its (south, north) latitudes and (west, east) longitudes.
type Box = tuple[tuple[float, float], tuple[float, float]]


def _box_row(feed_id: str, box: Box, **cells: str) -> dict[str, str]:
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
        **cells,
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


async def test_find_systems_meeting_the_circle_nearest_first(
    catalog_of: CatalogOf,
) -> None:
    """Test systems whose box meets the circle itself are found, nearest first.

    Those covering the center come first, by id. A box meeting the circle's
    edge is in; one overlapping only a corner of the box around the circle,
    outside the circle, is out.
    """
    catalog = catalog_of(
        [
            _box_row("covering", ((40.0, 41.0), (-75.0, -73.0))),
            # Its south edge 4.9 km north of the center.
            _box_row("edge", ((40.744, 40.8), (-74.1, -73.9))),
            _box_row("inside", ((40.69, 40.71), (-74.01, -73.99))),
            # Its southwest corner 5.7 km northeast of the center.
            _box_row("corner", ((40.735, 40.8), (-73.95, -73.9))),
            _box_row("outside", ((51.4, 51.6), (-0.2, 0.1))),
            # Its south edge 3.3 km north of the center.
            _box_row("overlapping", ((40.73, 41.0), (-74.1, -73.9))),
        ],
    )
    found = await async_find_gbfs_feeds(catalog, HOME_CIRCLE)
    assert [candidate.feed_id for candidate in found] == [
        "covering",
        "inside",
        "overlapping",
        "edge",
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


async def test_find_filters(catalog_of: CatalogOf) -> None:
    """Test systems without a URL, needing authentication or replaced are left out.

    So are systems whose URL carries credentials.

    A redirect without a target replaces nothing.
    """
    catalog = catalog_of(
        [
            _box_row("a", HOME_BOX, provider="A Bikes"),
            _box_row("keyed", HOME_BOX, **{"urls.authentication_type": "1"}),
            _box_row("no_url", HOME_BOX, **{"urls.direct_download": ""}),
            # Credentials in the catalog's URL aren't the user's to send.
            _box_row(
                "credentials",
                HOME_BOX,
                **{"urls.direct_download": "https://u:p@c.example.com/gbfs.json"},
            ),
            _box_row(
                "unstated",
                HOME_BOX,
                provider="",
                **{"urls.authentication_type": ""},
            ),
            _box_row("replaced", HOME_BOX, **{"redirect.id": "b"}),
            _box_row(
                "unredirected",
                HOME_BOX,
                provider="U Bikes",
                **{"redirect.comment": "Moved, no target"},
            ),
            _box_row("b", HOME_BOX, provider="B Bikes"),
        ],
    )
    found = await async_find_gbfs_feeds(catalog, HOME_CIRCLE)
    assert found == [
        GbfsCandidate(
            feed_id="a", name="A Bikes", url="https://a.example.com/gbfs.json"
        ),
        GbfsCandidate(
            feed_id="b", name="B Bikes", url="https://b.example.com/gbfs.json"
        ),
        GbfsCandidate(
            feed_id="unredirected",
            name="U Bikes",
            url="https://unredirected.example.com/gbfs.json",
        ),
        GbfsCandidate(
            feed_id="unstated",
            name="unstated",
            url="https://unstated.example.com/gbfs.json",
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
            _gtfs_row(
                "unfetchable_latest", **{"urls.latest": "ftp://files.example/x.zip"}
            ),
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
    assert {
        candidate.feed_id: candidate.name
        for candidate in await async_find_gtfs_feeds(catalog, HOME_CIRCLE)
    } == {
        "both": "Metro – Buses",
        "provider": "Metro",
        "name": "Buses",
        "neither": "neither",
    }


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
            _gtfs_row("shared-a"),
            _gtfs_row("shared-b"),
            _rt_row("shared-rt", "shared-a|shared-b", **keyed),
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
        _gtfs("shared-a", needs_api_key=True),
        _gtfs("shared-b", needs_api_key=True),
        _gtfs("typeless"),
        _gtfs("unknown"),
        _gtfs("urlless"),
    ]


async def test_find_gtfs_api_keys_on_every_page(
    catalog_of: CatalogOf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test realtime feeds past the first page of the catalog's list count."""
    monkeypatch.setattr("custom_components.mobility_data.catalog.GTFS_RT_PAGE_SIZE", 2)
    keyed = {
        "urls.authentication_type": "1",
        "urls.api_key_parameter_name": "key",
    }
    catalog = catalog_of(
        [
            _gtfs_row("free"),
            _gtfs_row("keyed"),
            _rt_row("a-rt", "free"),
            _rt_row("b-rt", "free"),
            _rt_row("c-rt", "free"),
            _rt_row("d-rt", "keyed", **keyed),
        ],
    )
    assert await async_find_gtfs_feeds(catalog, HOME_CIRCLE) == [
        _gtfs("free"),
        _gtfs("keyed", needs_api_key=True),
    ]


async def test_find_gtfs_export_replaced_mid_search(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed found in one export and gone from the next is still listed.

    The export can be replaced between the reads of a search (it was stale,
    and the server sent another); the search doesn't fail over it.
    """
    exports = [
        [_gtfs_row("gone"), _gtfs_row("kept")],
        [_gtfs_row("kept")],
    ]

    async def respond(method: str, url: URL, _: Any) -> AiohttpClientMockResponse:
        text = io.StringIO()
        writer = csv.DictWriter(text, HEADER, restval="")
        writer.writeheader()
        writer.writerows(exports.pop(0) if len(exports) > 1 else exports[0])
        return AiohttpClientMockResponse(
            method, url, text=text.getvalue(), headers={"Cache-Control": "no-cache"}
        )

    aioclient_mock.get(CATALOG_URL, side_effect=respond)
    client = MobilityFeedsClient(session=async_get_clientsession(hass))
    try:
        found = await async_find_gtfs_feeds(client.public_catalog, HOME_CIRCLE)
    finally:
        await client.close()
    assert found == [_gtfs("gone"), _gtfs("kept")]


async def test_find_gtfs_finds_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a search finding no GTFS feed returns none, reading the export once.

    No realtime feed is listed for none: each read of an export that can't
    be kept is a request.
    """
    text = io.StringIO()
    writer = csv.DictWriter(text, HEADER, restval="")
    writer.writeheader()
    writer.writerow(_gtfs_row("far", ((51.4, 51.6), (-0.2, 0.1))))
    aioclient_mock.get(
        CATALOG_URL, text=text.getvalue(), headers={"Cache-Control": "no-cache"}
    )
    client = MobilityFeedsClient(session=async_get_clientsession(hass))
    try:
        assert await async_find_gtfs_feeds(client.public_catalog, HOME_CIRCLE) == []
    finally:
        await client.close()
    assert aioclient_mock.call_count == 1


def test_gtfs_candidate_labels() -> None:
    """Test GTFS feeds are labelled by name, with the feed id where names repeat."""
    assert candidate_labels(
        [_gtfs("a", "Metro – Buses"), _gtfs("b", "Metro"), _gtfs("c", "Metro")]
    ) == {"a": "Metro – Buses", "b": "Metro (b)", "c": "Metro (c)"}
