"""Opening a GTFS feed: its schedule index and its realtime feeds."""

from collections.abc import Callable, Mapping
from typing import Any

from aiomobilitydatabase.feeds import (
    SourceAuthenticationError,
    StaticBuildProgress,
    TransitFeedHandle,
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
) -> TransitFeedHandle:
    """Open the feed that entry data names, downloading and indexing as needed.

    A catalog feed by its id, with its realtime feeds and the API key if
    any; else the schedule and the realtime feeds at the data's URLs. A
    realtime feed that fails is skipped for that call, and realtime calls
    within ``RT_MIN_INTERVAL`` of a download share it.
    """
    # A client of its own: closing it drops the parsed catalog export (which
    # no error of a failed open holds), and the handle keeps working on Home
    # Assistant's session. The export's copy in the cache directory makes
    # the next open a revalidation, not a download.
    client = async_create_client(hass)
    try:
        if CONF_FEED_ID in data:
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


def failure_text(err: Exception) -> str:
    """Say why a feed couldn't be opened or its schedule checked.

    A refused request (401 or 403) is named by its URL, which the library
    gives without credentials, and says whether credentials were refused:
    only those in a URL the user entered can be, since the schedule's
    download and the catalog export never carry the API key.
    """
    if not isinstance(err, SourceAuthenticationError):
        return str(err)
    where = err.url or "The server"
    if err.credentials_sent:
        return f"{where} refused the credentials in the feed's URL ({err.status})"
    return f"{where} refused the download ({err.status})"
