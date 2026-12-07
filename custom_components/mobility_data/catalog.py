"""Feeds in the Mobility Database's public catalog around a circle."""

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass

from aiomobilitydatabase import BoundingBox, FeedStatus
from aiomobilitydatabase.feeds import (
    Circle,
    PublicCatalog,
    PublicGtfsFeed,
    PublicGtfsRtFeed,
    feed_url_problem,
    takes_api_key,
)

from homeassistant.util.location import distance

# A GTFS feed whose box has a longer diagonal covers a large region, in meters.
LARGE_REGION_M = 200_000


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


async def async_find_gbfs_feeds(
    catalog: PublicCatalog, circle: Circle
) -> list[GbfsCandidate]:
    """Return the catalog's GBFS systems whose box meets the circle, nearest first.

    Left out: systems without an auto-discovery URL, systems that need
    authentication, and systems the catalog redirects to a replacement (which
    is a catalog row of its own). In the catalog's order: by the distance
    from the circle's center to the box (0 for a box covering the center),
    then by id.
    """
    return [
        GbfsCandidate(
            feed_id=feed.id,
            name=feed.provider or feed.id,
            url=feed.source_info.producer_url,
        )
        for feed in await catalog.get_gbfs_feeds_in(circle)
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


async def async_find_gtfs_feeds(
    catalog: PublicCatalog, circle: Circle
) -> list[GtfsCandidate]:
    """Return the catalog's GTFS feeds whose box meets the circle, nearest first.

    Left out: feeds whose status is set and not active, feeds the catalog
    redirects to a replacement, and feeds without a hosted copy of their
    schedule, which is what a catalog feed is built from (never the
    producer's URL, so whether that needs authentication doesn't matter).
    A realtime feed taking an API key doesn't leave out its schedule: the
    key is asked for when it is added. Order as :func:`async_find_gbfs_feeds`.
    """
    found = [
        feed
        for feed in await catalog.get_gtfs_feeds_in(circle)
        if feed.status in (None, FeedStatus.ACTIVE)
        and feed.latest_url is not None
        and not any(redirect.target_id for redirect in feed.redirects)
    ]
    # The realtime feeds the feed's handle would send a key to: live ones
    # that say where the key goes.
    keyed: dict[str, list[PublicGtfsRtFeed]] = {
        feed.id: [
            rt_feed
            for rt_feed in await catalog.get_gtfs_feed_gtfs_rt_feeds(feed.id)
            if takes_api_key(rt_feed)
        ]
        for feed in found
    }
    return [
        GtfsCandidate(
            feed_id=feed.id,
            name=_gtfs_name(feed),
            large_region=_is_large_region(feed.bounding_box),
            needs_api_key=bool(keyed[feed.id]),
            api_key_url=next(
                (
                    url
                    for rt_feed in keyed[feed.id]
                    if (url := rt_feed.source_info.authentication_info_url)
                    and feed_url_problem(url) is None
                ),
                None,
            ),
        )
        for feed in found
    ]
