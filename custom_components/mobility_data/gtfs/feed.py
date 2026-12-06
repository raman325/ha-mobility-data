"""Opening a GTFS feed: its schedule index and its realtime feeds."""

from collections.abc import Callable, Mapping
import traceback
from typing import Any

from aiomobilitydatabase.feeds import StaticBuildProgress, TransitFeedHandle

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
    # A client of its own: closing it drops the parsed catalog export, and the
    # handle keeps working on Home Assistant's session.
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
    except BaseException as err:
        # The frames of a failed open hold the parsed export; a caller that
        # keeps the error (a coordinator's last_exception) mustn't keep it.
        _clear_frames(err)
        raise
    finally:
        await client.close()


def _clear_frames(err: BaseException) -> None:
    """Drop the local variables of an error's frames, and of the errors it holds."""
    stack: list[BaseException | None] = [err]
    seen: set[int] = set()
    while stack:
        if (current := stack.pop()) is None or id(current) in seen:
            continue
        seen.add(id(current))
        traceback.clear_frames(current.__traceback__)
        stack += (current.__cause__, current.__context__)
        if isinstance(current, BaseExceptionGroup):
            stack += current.exceptions
