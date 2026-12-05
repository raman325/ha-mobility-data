"""Feeds in the Mobility Database's public catalog around a circle."""

from dataclasses import dataclass
import math

from aiomobilitydatabase import BoundingFilterMethod
from aiomobilitydatabase.feeds import Circle, PublicCatalog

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


async def async_find_gbfs_feeds(
    catalog: PublicCatalog, circle: Circle
) -> list[GbfsCandidate]:
    """Return the catalog's GBFS systems whose coverage overlaps the circle.

    Left out: systems without an auto-discovery URL, and systems that need
    authentication. Each system once, in catalog order within each box.
    """
    found: dict[str, GbfsCandidate] = {}
    for latitudes, longitudes in circle_boxes(circle):
        for feed in await catalog.get_gbfs_feeds(
            limit=0,
            dataset_latitudes=latitudes,
            dataset_longitudes=longitudes,
            bounding_filter_method=BoundingFilterMethod.PARTIALLY_ENCLOSED,
        ):
            source = feed.source_info
            if (
                feed.id in found
                or source.producer_url is None
                or source.authentication_type not in (None, 0)
            ):
                continue
            found[feed.id] = GbfsCandidate(
                feed_id=feed.id,
                name=feed.provider or feed.id,
                url=source.producer_url,
            )
    return list(found.values())
