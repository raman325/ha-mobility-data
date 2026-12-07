"""Reading a GBFS system before it is added."""

from collections.abc import Mapping

from aiomobilitydatabase.feeds import (
    FeedParseError,
    GbfsSystemInfo,
    SourceAuthenticationError,
    SourceConnectionError,
    feed_url_problem,
)
from yarl import URL

from homeassistant.core import HomeAssistant

from custom_components.mobility_data.client import (
    async_get_client,
    url_without_credentials,
)

from .const import STATION_FILE, VEHICLE_FILES


class CannotAddSystem(Exception):
    """The URL doesn't lead to a GBFS system this integration can add."""

    def __init__(
        self, reason: str, placeholders: Mapping[str, str] | None = None
    ) -> None:
        """Keep the translation key saying why, and what its text names."""
        super().__init__(reason)
        self.reason = reason
        self.placeholders: Mapping[str, str] = placeholders or {}


async def async_read_system(hass: HomeAssistant, url: str) -> GbfsSystemInfo:
    """Read a system's identity, requiring it to list stations or vehicles.

    A system qualifies if it lists a station file or a vehicle file, even if
    it has no stations or vehicles right now (a seasonal system). The station
    and vehicle files it lists are read (a docked system's optional vehicle
    file may be missing), so a broken feed is refused here instead of failing
    setup.
    """
    # The reason never holds any part of the URL, so it can be shown.
    if (problem := feed_url_problem(url)) is not None:
        raise CannotAddSystem("invalid_url", {"problem": problem})
    try:
        feed = await async_get_client(hass).get_gbfs_feed_from_url(url)
        system = await feed.get_system_info()
        files = await feed.get_file_names()
        # Each is empty when its file isn't listed. A listed file that can't be
        # read raises, except a docked system's optional vehicle file.
        await feed.get_stations()
        if VEHICLE_FILES & files:
            await feed.get_vehicles()
    except SourceAuthenticationError as err:
        # Credentials in the URL are sent, as Basic auth.
        raise CannotAddSystem(
            "credentials_refused" if err.credentials_sent else "authentication_required"
        ) from err
    except SourceConnectionError as err:
        raise CannotAddSystem("cannot_connect") from err
    except FeedParseError as err:
        raise CannotAddSystem("invalid_feed") from err
    if STATION_FILE not in files and not VEHICLE_FILES & files:
        raise CannotAddSystem("no_data")
    return system


def system_title(system: GbfsSystemInfo, url: str, fallback: str | None = None) -> str:
    """Name a system by itself, then by what found it, then by its host."""
    return (
        system.name
        or system.operator
        or fallback
        or URL(url).host
        or url_without_credentials(url)
    )
