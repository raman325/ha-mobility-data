"""Reading a GBFS system before it is added."""

from collections.abc import Mapping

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


def _origin(url: URL) -> tuple[str, str | None, int | None]:
    """Return a URL's RFC 6454 origin as the library compares origins.

    Scheme, host and port, a default port named or not being the same.
    """
    return url.scheme, url.raw_host, url.port


def _is_listed_file_at_origin(refused_url: str | None, url: str) -> bool:
    """Return whether a refused request was for a listed file at the URL's origin.

    ``refused_url`` is the URL the refused request asked for, as the
    library gives it: without credentials, query or fragment. The
    discovery document itself is not a listed file: refused without the
    URL's credentials, a redirect to another origin left them behind.
    A listed file at the URL's origin is sent them unless the system gives
    it credentials of its own, or it redirects to another origin.
    """
    # Compared as the library writes the refused URL: yarl compares the
    # netloc as written, keeping a default port the text leaves out.
    discovery = URL(url).with_user(None).with_query(None).with_fragment(None)
    return (
        refused_url is not None
        and refused_url != str(discovery)
        and _origin(URL(refused_url)) == _origin(discovery)
    )


async def async_open_system(hass: HomeAssistant, url: str) -> GbfsFeedHandle:
    """Open a GBFS system by its auto-discovery URL, with the URL's credentials.

    The library sends a discovery URL's credentials, as Basic auth, to
    every file at the URL's origin (through a redirect too, while it stays
    there), never to another origin; a file URL with credentials of its own
    gets those instead. A refusal of a request that carried them says
    credentials were sent.
    """
    return await async_get_client(hass).get_gbfs_feed_from_url(url)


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
        feed = await async_open_system(hass, url)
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
        if not _has_credentials(url):
            # A listed file's own credentials refused can't be told from
            # none sent: the library says neither are the caller's.
            raise CannotAddSystem("authentication_required") from err
        if _is_listed_file_at_origin(err.url, url):
            raise CannotAddSystem("file_credentials_refused") from err
        # The URL's credentials don't go to another origin than its own.
        raise CannotAddSystem("credentials_not_sent") from err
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
