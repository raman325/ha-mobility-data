"""Opening a GTFS feed: its schedule index and its realtime feeds."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from aiomobilitydatabase import MobilityDatabaseError, MobilityDatabaseNotFoundError
from aiomobilitydatabase.feeds import (
    FeedParseError,
    PublicCatalog,
    StaticBuildProgress,
    StaticDataUnavailableError,
    TransitFeedHandle,
    WrongFeedTypeError,
)
from aiomobilitydatabase.feeds.const import PROD_PUBLIC_CATALOG_URL

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.client import async_create_client

from .const import (
    CONF_FEED_ID,
    CONF_SERVICE_ALERTS_URL,
    CONF_STATIC_URL,
    CONF_TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL,
    RT_MIN_INTERVAL,
)


class CatalogUnreadableError(MobilityDatabaseError):
    """The catalog export couldn't be read, so a feed couldn't be looked up.

    It passes: MobilityData republishes the export. Only a schedule that
    can't be read (``FeedParseError``) lasts until its producer publishes
    another, so the export's parse error is told apart by the document it
    names (its ``url``), not by its text.
    """


@contextmanager
def _export_unreadable_passes() -> Iterator[None]:
    """Raise a ``FeedParseError`` of the catalog export as ``CatalogUnreadableError``.

    The integration's clients read the library's default export, which an
    error names without credentials, query or fragment: it has none. That
    covers an export read back while being released, too.
    """
    try:
        yield
    except FeedParseError as err:
        if err.url != PROD_PUBLIC_CATALOG_URL:
            raise
        raise CatalogUnreadableError(str(err)) from err


def _urls(data: Mapping[str, Any], key: str) -> list[str] | None:
    """Return the realtime URL of one kind the data has, as a list, if any."""
    return [url] if (url := data.get(key)) else None


async def async_open_feed(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    on_progress: Callable[[StaticBuildProgress], None] | None = None,
) -> TransitFeedHandle:
    """Open the feed that entry data names, downloading and indexing as needed.

    A catalog feed by its id, with its realtime feeds and the API key if
    any; else the schedule and the realtime feeds at the data's URLs. A
    realtime feed that fails is skipped for that call, and realtime calls
    within ``RT_MIN_INTERVAL`` of a download share it.

    A catalog feed is first checked as the daily check does (see
    :func:`_async_check_listed`), so both decide alike whether the catalog
    still gives its schedule: an id it now lists as a GTFS Realtime feed
    isn't opened as the schedule that feed references. An export that
    can't be read raises ``CatalogUnreadableError``; a ``FeedParseError``
    is the schedule's.
    """
    # A client of its own: closing it drops the parsed catalog export (which
    # no error of a failed open holds), and the handle keeps working on Home
    # Assistant's session. The export's copy in the cache directory makes
    # the next open a revalidation, not a download.
    client = async_create_client(hass)
    try:
        if CONF_FEED_ID in data:
            # The open reads the export's parse the check left on the client,
            # unless the export must be revalidated first.
            await _async_check_listed(client.public_catalog, data[CONF_FEED_ID])
            with _export_unreadable_passes():
                return await client.public_catalog.get_transit_feed(
                    data[CONF_FEED_ID],
                    api_key=data.get(CONF_API_KEY),
                    on_progress=on_progress,
                    rt_min_interval=RT_MIN_INTERVAL,
                    skip_failed_realtime=True,
                )
        return await client.get_transit_feed_from_urls(
            data[CONF_STATIC_URL],
            trip_updates_urls=_urls(data, CONF_TRIP_UPDATES_URL),
            vehicle_positions_urls=_urls(data, CONF_VEHICLE_POSITIONS_URL),
            service_alerts_urls=_urls(data, CONF_SERVICE_ALERTS_URL),
            on_progress=on_progress,
            rt_min_interval=RT_MIN_INTERVAL,
            skip_failed_realtime=True,
        )
    finally:
        await client.close()


async def async_check_listed(hass: HomeAssistant, feed_id: str) -> None:
    """Raise why the catalog no longer gives a feed's schedule, if it doesn't.

    A catalog feed's handle checks only its hosted copy for a new dataset,
    so it never notices the catalog dropping the feed, listing its id as
    another kind of feed now, or keeping no copy of it anymore: this reads
    the catalog for that (see :func:`_async_check_listed`).
    """
    client = async_create_client(hass)  # closed, as for an open
    try:
        await _async_check_listed(client.public_catalog, feed_id)
    finally:
        await client.close()


async def _async_check_listed(catalog: PublicCatalog, feed_id: str) -> None:
    """Raise why the catalog doesn't give a feed's schedule, for open and check.

    The entry was added for a GTFS schedule feed, so an id the catalog no
    longer lists as one isn't listed: ``MobilityDatabaseNotFoundError``,
    also for an id now a GTFS Realtime feed's, and ``WrongFeedTypeError``
    for a GBFS system's. ``StaticDataUnavailableError`` for a feed without
    a hosted copy, ``CatalogUnreadableError`` for an export that can't be
    read, and whatever else reading the catalog raises.
    """
    try:
        with _export_unreadable_passes():
            feed = await catalog.get_gtfs_feed(feed_id)
    except MobilityDatabaseNotFoundError as err:
        # Looked up by type: a GBFS system's id isn't found either.
        if not await _async_lists_gbfs(catalog, feed_id):
            raise
        raise WrongFeedTypeError(f"Feed {feed_id} is GBFS") from err
    if feed.latest_url is None:
        raise StaticDataUnavailableError("The feed has no hosted static dataset")


async def _async_lists_gbfs(catalog: PublicCatalog, feed_id: str) -> bool:
    """Return if the catalog lists the id as a GBFS system, read as it was."""
    try:
        await catalog.get_gbfs_feed(feed_id)
    except MobilityDatabaseError:
        return False
    return True
