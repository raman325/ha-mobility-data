"""The Mobility Database clients of the integration."""

from pathlib import Path

from aiomobilitydatabase.feeds import MobilityFeedsClient, SourceAuthenticationError

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATA_CLIENT: HassKey[MobilityFeedsClient] = HassKey(f"{DOMAIN}_client")


def cache_dir(hass: HomeAssistant) -> Path:
    """Return the directory the schedules are indexed in.

    Home Assistant's cache, which backups leave out: an index is rebuilt
    from the feed's download whenever it is missing.
    """
    return Path(hass.config.cache_path(DOMAIN))


def url_without_credentials(url: str) -> str:
    """Return a URL without the user and password it carries, else as given.

    For what a URL may be shown or identified by. Only the credentials and
    their ``@`` go, so it is the URL entered without them, character for
    character. The authority ends at the first ``/``, ``?`` or ``#``, and
    the host follows its last ``@``, as an http(s) URL is parsed.
    """
    scheme, separator, rest = url.partition("://")
    end = min(
        (index for char in "/?#" if (index := rest.find(char)) != -1),
        default=len(rest),
    )
    authority = rest[:end]
    if "@" not in authority:
        return url
    return f"{scheme}{separator}{authority.rpartition('@')[2]}{rest[end:]}"


def failure_text(err: Exception) -> str:
    """Say why a feed couldn't be read, for a log or a message.

    A refused request (401 or 403) is named by its URL, which the library
    gives without credentials, and says whether credentials were refused.
    Where this is used, only those in a URL the user entered can be: a GTFS
    schedule's download and the catalog export never carry the API key,
    and a GBFS system's credentials are its URL's. A refused key is asked
    for again instead.
    """
    if not isinstance(err, SourceAuthenticationError):
        return str(err)
    where = err.url or "The server"
    if err.credentials_sent:
        return f"{where} refused the credentials in the feed's URL ({err.status})"
    return f"{where} refused the request ({err.status})"


@callback
def async_create_client(hass: HomeAssistant) -> MobilityFeedsClient:
    """Return a new client on Home Assistant's session, indexing in the cache.

    Every client of the integration is made here, so all of them index
    schedules in the same directory, which removing an entry purges.

    The clients read the library's default catalog export
    (``PROD_PUBLIC_CATALOG_URL``): the GTFS feeds tell an export that can't
    be read from a schedule that can't by a ``FeedParseError``'s ``url``
    being that one (see ``gtfs.feed``), so passing another export here
    must change that test too.
    """
    return MobilityFeedsClient(
        session=async_get_clientsession(hass), cache_dir=cache_dir(hass)
    )


@callback
def async_get_client(hass: HomeAssistant) -> MobilityFeedsClient:
    """Return the client the GBFS entries and their checks share.

    It needs no closing: it owns neither Home Assistant's session nor a
    token. Not for the public catalog: reading the export starts a timer
    releasing its parse, which only closing the client cancels, so searches
    and feed opens use a client of their own and close it.
    """
    if (client := hass.data.get(DATA_CLIENT)) is None:
        client = hass.data[DATA_CLIENT] = async_create_client(hass)
    return client
