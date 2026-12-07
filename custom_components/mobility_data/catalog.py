"""Feeds in the Mobility Database's public catalog around a circle."""

from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
import math

from aiomobilitydatabase import BoundingBox, BoundingFilterMethod, FeedStatus
from aiomobilitydatabase.feeds import (
    Circle,
    PublicCatalog,
    PublicGbfsFeed,
    PublicGtfsFeed,
    PublicGtfsRtFeed,
    feed_url_problem,
)

from homeassistant.util.location import distance

# Kilometers per degree of latitude, and of longitude at the equator.
KM_PER_DEGREE = 111.32
# The catalog's largest page of GTFS feeds, and of GTFS Realtime feeds.
GTFS_PAGE_SIZE = 2500
GTFS_RT_PAGE_SIZE = 1000
# A GTFS feed whose box has a longer diagonal covers a large region, in meters.
LARGE_REGION_M = 200_000
# The catalog's authentication types that take an API key: as a query
# parameter, as a header.
API_KEY_AUTHENTICATION_TYPES = (1, 2)

type Box = tuple[tuple[float, float], tuple[float, float]]


def circle_boxes(circle: Circle) -> list[Box]:
    """Return the (latitudes, longitudes) boxes covering a circle.

    One box, or two when it crosses the 180° meridian. A box reaching a pole
    takes every longitude. One that doesn't never spans all of them: that
    needs a radius of 180° * cos(latitude), and staying off the pole one
    below 90° - latitude, which is less.
    """
    radius_km = circle.radius_m / 1000
    lat_delta = radius_km / KM_PER_DEGREE
    latitudes = (
        max(circle.latitude - lat_delta, -90.0),
        min(circle.latitude + lat_delta, 90.0),
    )
    if latitudes[0] <= -90 or latitudes[1] >= 90:
        return [(latitudes, (-180.0, 180.0))]
    lon_delta = radius_km / (KM_PER_DEGREE * math.cos(math.radians(circle.latitude)))
    west = circle.longitude - lon_delta
    east = circle.longitude + lon_delta
    if west < -180:
        return [(latitudes, (west + 360, 180.0)), (latitudes, (-180.0, east))]
    if east > 180:
        return [(latitudes, (west, 180.0)), (latitudes, (-180.0, east - 360))]
    return [(latitudes, (west, east))]


@dataclass(frozen=True, kw_only=True)
class GbfsCandidate:
    """A GBFS system the catalog lists, and where to read it."""

    feed_id: str
    name: str
    url: str


@dataclass(frozen=True, kw_only=True)
class GtfsCandidate:
    """A GTFS feed the catalog lists, and what adding it takes."""

    feed_id: str
    name: str
    # Whether the feed's box has a diagonal longer than LARGE_REGION_M.
    large_region: bool
    # Whether a realtime feed of it takes an API key, and the page the
    # producer explains getting one on.
    needs_api_key: bool
    api_key_url: str | None


def candidate_labels(
    candidates: Collection[GbfsCandidate | GtfsCandidate],
) -> dict[str, str]:
    """Label each candidate by name, adding the feed id where names repeat.

    The catalog names GBFS systems by provider, and a provider can run several
    systems or GTFS feeds close together.
    """
    counts = Counter(candidate.name for candidate in candidates)
    return {
        candidate.feed_id: (
            candidate.name
            if counts[candidate.name] == 1
            else f"{candidate.name} ({candidate.feed_id})"
        )
        for candidate in candidates
    }


async def async_feeds_in_circle[F: PublicGbfsFeed | PublicGtfsFeed](
    circle: Circle,
    query: Callable[[Box, BoundingFilterMethod], Awaitable[list[F]]],
) -> list[F]:
    """Return the feeds whose box overlaps, covers or lies within the circle's.

    ``query`` returns the catalog's feeds passing one bounding filter for one
    box. The catalog's partially enclosed filter is "overlaps or covers": a
    feed the box encloses needs the completely enclosed one too. Each feed
    once: per box, those overlapping or covering it, then those inside it.
    """
    found: dict[str, F] = {}
    for box in circle_boxes(circle):
        for method in (
            BoundingFilterMethod.PARTIALLY_ENCLOSED,
            BoundingFilterMethod.COMPLETELY_ENCLOSED,
        ):
            for feed in await query(box, method):
                found.setdefault(feed.id, feed)
    return list(found.values())


async def async_find_gbfs_feeds(
    catalog: PublicCatalog, circle: Circle
) -> list[GbfsCandidate]:
    """Return the catalog's GBFS systems whose box overlaps or lies within the circle's.

    Left out: systems without an auto-discovery URL, systems that need
    authentication, and systems the catalog redirects to a replacement (which
    is a catalog row of its own). Order as :func:`async_feeds_in_circle`.
    """

    async def query(box: Box, method: BoundingFilterMethod) -> list[PublicGbfsFeed]:
        latitudes, longitudes = box
        return await catalog.get_gbfs_feeds(
            limit=0,
            dataset_latitudes=latitudes,
            dataset_longitudes=longitudes,
            bounding_filter_method=method,
        )

    return [
        GbfsCandidate(
            feed_id=feed.id,
            name=feed.provider or feed.id,
            url=feed.source_info.producer_url,
        )
        for feed in await async_feeds_in_circle(circle, query)
        if feed.source_info.producer_url is not None
        and feed.source_info.authentication_type in (None, 0)
        and not any(redirect.target_id for redirect in feed.redirects or ())
    ]


def _gtfs_name(feed: PublicGtfsFeed) -> str:
    """Name a GTFS feed by its provider and feed name, either alone, else its id."""
    return " – ".join(part for part in (feed.provider, feed.feed_name) if part) or (
        feed.id
    )


def _is_large_region(box: BoundingBox | None) -> bool:
    """Return whether a box has a diagonal longer than LARGE_REGION_M.

    A box spanning more than half the globe's longitudes (one across the
    antimeridian, read as the catalog's filter reads it) is large, as is
    one whose diagonal can't be measured.
    """
    return (
        box is not None
        and box.minimum_latitude is not None
        and box.minimum_longitude is not None
        and box.maximum_latitude is not None
        and box.maximum_longitude is not None
        and (
            box.maximum_longitude - box.minimum_longitude > 180
            or (
                diagonal := distance(
                    box.minimum_latitude,
                    box.minimum_longitude,
                    box.maximum_latitude,
                    box.maximum_longitude,
                )
            )
            is None
            or diagonal > LARGE_REGION_M
        )
    )


def _takes_api_key(feed: PublicGtfsRtFeed) -> bool:
    """Return whether the library sends an API key to a realtime feed.

    It fetches a feed only for an entity type it knows and only from its
    URL, and sends the key only where the feed says it goes.
    """
    source_info = feed.source_info
    return (
        bool(feed.entity_types)
        and bool(source_info.producer_url)
        and source_info.authentication_type in API_KEY_AUTHENTICATION_TYPES
        and bool(source_info.api_key_parameter_name)
    )


async def _async_keyed_rt_feeds(
    catalog: PublicCatalog,
) -> dict[str, list[PublicGtfsRtFeed]]:
    """Return the realtime feeds taking an API key, by the GTFS feeds they serve."""
    keyed: dict[str, list[PublicGtfsRtFeed]] = {}
    offset = 0
    while True:
        page = await catalog.get_gtfs_rt_feeds(limit=GTFS_RT_PAGE_SIZE, offset=offset)
        for feed in page:
            if _takes_api_key(feed):
                for feed_id in feed.feed_references:
                    keyed.setdefault(feed_id, []).append(feed)
        if len(page) < GTFS_RT_PAGE_SIZE:
            return keyed
        offset += len(page)


async def async_find_gtfs_feeds(
    catalog: PublicCatalog, circle: Circle
) -> list[GtfsCandidate]:
    """Return the catalog's GTFS feeds whose box overlaps or lies within the circle's.

    Left out: feeds whose status is set and not active, feeds without a
    producer URL, feeds whose schedule needs authentication, and feeds the
    catalog redirects to a replacement. A realtime feed taking an API key
    doesn't leave out its schedule: the key is asked for when it is added.
    Order as :func:`async_feeds_in_circle`.
    """

    async def query(box: Box, method: BoundingFilterMethod) -> list[PublicGtfsFeed]:
        latitudes, longitudes = box
        feeds: list[PublicGtfsFeed] = []
        while True:
            page = await catalog.get_gtfs_feeds(
                limit=GTFS_PAGE_SIZE,
                offset=len(feeds),
                dataset_latitudes=latitudes,
                dataset_longitudes=longitudes,
                bounding_filter_method=method,
            )
            feeds.extend(page)
            if len(page) < GTFS_PAGE_SIZE:
                return feeds

    found = [
        feed
        for feed in await async_feeds_in_circle(circle, query)
        if feed.status in (None, FeedStatus.ACTIVE)
        and feed.source_info.producer_url is not None
        and feed.source_info.authentication_type in (None, 0)
        and not any(redirect.target_id for redirect in feed.redirects)
    ]
    if not found:
        return []
    keyed = await _async_keyed_rt_feeds(catalog)
    return [
        GtfsCandidate(
            feed_id=feed.id,
            name=_gtfs_name(feed),
            large_region=_is_large_region(feed.bounding_box),
            needs_api_key=feed.id in keyed,
            api_key_url=next(
                (
                    url
                    for rt_feed in keyed.get(feed.id, ())
                    if (url := rt_feed.source_info.authentication_info_url)
                    and feed_url_problem(url) is None
                ),
                None,
            ),
        )
        for feed in found
    ]
