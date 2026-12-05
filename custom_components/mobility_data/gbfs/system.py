"""Reading a GBFS system before it is added."""

from http import HTTPStatus

from aiomobilitydatabase.feeds import (
    FeedParseError,
    GbfsSystemInfo,
    MobilityFeedsClient,
    SourceConnectionError,
)
from yarl import URL

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.const import STATION_FILE, VEHICLE_FILES


class CannotAddSystem(Exception):
    """The URL doesn't lead to a GBFS system this integration can add."""

    def __init__(self, reason: str) -> None:
        """Keep the translation key saying why."""
        super().__init__(reason)
        self.reason = reason


async def async_read_system(hass: HomeAssistant, url: str) -> GbfsSystemInfo:
    """Read a system's identity, requiring it to list stations or vehicles.

    A system qualifies if it lists a station file or a vehicle file, even if
    it has no stations or vehicles right now (a seasonal system). The station
    and vehicle files it lists are read (a docked system's optional vehicle
    file may be missing), so a broken feed is refused here instead of failing
    setup.
    """
    if not is_http_url(url):
        raise CannotAddSystem("invalid_url")
    client = MobilityFeedsClient(session=async_get_clientsession(hass))
    try:
        feed = await client.get_gbfs_feed_from_url(url)
        system = await feed.get_system_info()
        files = await feed.get_file_names()
        # Each is empty when its file isn't listed. A listed file that can't be
        # read raises, except a docked system's optional vehicle file.
        await feed.get_stations()
        if VEHICLE_FILES & files:
            await feed.get_vehicles()
    except SourceConnectionError as err:
        # The library reports a rejected GBFS request (401/403) this way.
        if err.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise CannotAddSystem("authentication_required") from err
        raise CannotAddSystem("cannot_connect") from err
    except FeedParseError as err:
        raise CannotAddSystem("invalid_feed") from err
    if STATION_FILE not in files and not VEHICLE_FILES & files:
        raise CannotAddSystem("no_data")
    return system


def system_title(system: GbfsSystemInfo, url: str, fallback: str | None = None) -> str:
    """Name a system by itself, then by what found it, then by its host."""
    return system.name or system.operator or fallback or URL(url).host or url


def is_http_url(url: str) -> bool:
    """Return whether the URL is an http or https URL with a host."""
    try:
        return (parsed := URL(url)).scheme in ("http", "https") and bool(parsed.host)
    except ValueError:
        return False
