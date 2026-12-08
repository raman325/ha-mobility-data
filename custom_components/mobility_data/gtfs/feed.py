"""Opening a GTFS feed: its schedule index and its realtime feeds."""

from collections.abc import Callable, Mapping
from typing import Any

from aiomobilitydatabase import MobilityDatabaseNotFoundError
from aiomobilitydatabase.feeds import (
    MobilityFeedsClient,
    PublicCatalog,
    StaticBuildProgress,
    TransitFeedHandle,
    WrongFeedTypeError,
)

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


def _urls(data: Mapping[str, Any], key: str) -> list[str] | None:
    """Return the realtime URL of one kind the data has, as a list, if any."""
    return [url] if (url := data.get(key)) else None


async def async_open_feed(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    on_progress: Callable[[StaticBuildProgress], None] | None = None,
    *,
    client: MobilityFeedsClient | None = None,
) -> TransitFeedHandle:
    """Open the feed that entry data names, downloading and indexing as needed.

    A catalog feed by its id, with its realtime feeds and the API key if
    any; else the schedule and the realtime feeds at the data's URLs. A
    realtime feed that fails is skipped for that call, and realtime calls
    within ``RT_MIN_INTERVAL`` of a download share it.

    A catalog feed's open decides as the daily
    ``refresh_static(check_listing=True)`` does whether the catalog still
    gives its schedule: an id it now lists as a GTFS Realtime feed isn't
    opened as the schedule that feed references (see
    :func:`_async_refuse_realtime_id`). An export that can't be read raises
    ``PublicCatalogParseError``; any other ``FeedParseError`` is the
    schedule's.

    Opened with ``client``, or a new client. Either way the client is
    closed as the open ends: that drops the parsed catalog export (which
    no error of a failed open holds), and the handle keeps working on Home
    Assistant's session. The export's copy in the cache directory makes
    the next open a revalidation, not a download. The handle reads the
    export through the client again for a listing check, which a caller
    keeping it closes again afterwards.
    """
    if client is None:
        client = async_create_client(hass)
    try:
        if CONF_FEED_ID in data:
            # The open reads the export's parse the check left on the client,
            # unless the export must be revalidated first.
            await _async_refuse_realtime_id(client.public_catalog, data[CONF_FEED_ID])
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


async def _async_refuse_realtime_id(catalog: PublicCatalog, feed_id: str) -> None:
    """Raise ``WrongFeedTypeError`` if the catalog lists the id as GTFS Realtime.

    The entry was added for a GTFS schedule feed, but the library opens a
    realtime feed's id as the schedule it references. Each other answer
    is the library's, as the daily ``refresh_static(check_listing=True)``
    gives it: ``MobilityDatabaseNotFoundError`` for an id it doesn't list,
    ``WrongFeedTypeError`` for a GBFS system's, and
    ``StaticDataUnavailableError`` for a feed without a hosted copy.
    """
    try:
        await catalog.get_gtfs_rt_feed(feed_id)
    except MobilityDatabaseNotFoundError:
        return
    raise WrongFeedTypeError(f"Feed {feed_id} is listed as GTFS Realtime, not GTFS")
