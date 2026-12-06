"""Feeds in the Mobility Database's public catalog around a circle."""

from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
import math

from aiomobilitydatabase import BoundingFilterMethod
from aiomobilitydatabase.feeds import (
    Circle,
    PublicCatalog,
    PublicGbfsFeed,
    PublicGtfsFeed,
)

# Kilometers per degree of latitude, and of longitude at the equator.
KM_PER_DEGREE = 111.32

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


def candidate_labels(candidates: Collection[GbfsCandidate]) -> dict[str, str]:
    """Label each candidate by name, adding the feed id where names repeat.

    The catalog names GBFS systems by provider, and a provider can run several
    systems close together.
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
