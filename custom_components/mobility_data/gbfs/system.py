"""Reading a GBFS system before it is added."""

from collections.abc import Mapping

from aiohttp import encode_basic_auth
from aiomobilitydatabase.feeds import (
    FeedParseError,
    GbfsFeedHandle,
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


def _has_credentials(url: str) -> bool:
    """Return whether a URL carries a user or a password, as the library reads it."""
    parsed = URL(url)
    return parsed.raw_user is not None or parsed.raw_password is not None


async def async_open_system(
    hass: HomeAssistant, url: str, *, entered: bool = True
) -> GbfsFeedHandle:
    """Open a GBFS system by its auto-discovery URL, with the URL's credentials.

    The library sends a discovery URL's own credentials to that URL only,
    not to the files gbfs.json lists, which a system protecting its feed
    protects too. Sent instead as an Authorization header, they go to every
    file at the discovery URL's origin (through a redirect too, while it
    stays there), never to another origin, and a refusal of a request that
    carried them says credentials were sent. As the library sends a URL's
    credentials: Basic auth of the user and password, percent-escapes
    decoded, in Latin-1 (feed_url_problem refused any it can't carry).

    Only for a URL the user ``entered``: credentials in one taken from the
    catalog are the catalog's, which the library alone handles.
    """
    client = async_get_client(hass)
    if not entered or not _has_credentials(url):
        return await client.get_gbfs_feed_from_url(url)
    parsed = URL(url)
    auth = encode_basic_auth(parsed.user or "", parsed.password or "", "latin-1")
    return await client.get_gbfs_feed_from_url(
        url_without_credentials(url), headers={"Authorization": auth}
    )


async def async_read_system(
    hass: HomeAssistant, url: str, *, entered: bool = True
) -> GbfsSystemInfo:
    """Read a system's identity, requiring it to list stations or vehicles.

    A system qualifies if it lists a station file or a vehicle file, even if
    it has no stations or vehicles right now (a seasonal system). The station
    and vehicle files it lists are read (a docked system's optional vehicle
    file may be missing), so a broken feed is refused here instead of failing
    setup. ``entered``: whether the user entered the URL (see
    :func:`async_open_system`).
    """
    # The reason never holds any part of the URL, so it can be shown.
    if (problem := feed_url_problem(url)) is not None:
        raise CannotAddSystem("invalid_url", {"problem": problem})
    try:
        feed = await async_open_system(hass, url, entered=entered)
        system = await feed.get_system_info()
        files = await feed.get_file_names()
        # Each is empty when its file isn't listed. A listed file that can't be
        # read raises, except a docked system's optional vehicle file.
        await feed.get_stations()
        if VEHICLE_FILES & files:
            await feed.get_vehicles()
    except SourceAuthenticationError as err:
        if err.credentials_sent:
            raise CannotAddSystem("credentials_refused") from err
        # The URL's credentials don't go to another origin than its own.
        raise CannotAddSystem(
            "credentials_not_sent"
            if entered and _has_credentials(url)
            else "authentication_required"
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
