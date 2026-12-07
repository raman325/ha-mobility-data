"""The Mobility Database clients of the integration."""

from pathlib import Path

from aiomobilitydatabase.feeds import MobilityFeedsClient
from yarl import URL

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


def is_http_url(url: str) -> bool:
    """Return whether the URL is an http or https URL with a host."""
    try:
        return (parsed := URL(url)).scheme in ("http", "https") and bool(parsed.host)
    except ValueError:
        return False


@callback
def async_create_client(hass: HomeAssistant) -> MobilityFeedsClient:
    """Return a new client on Home Assistant's session, indexing in the cache.

    Every client of the integration is made here, so all of them index
    schedules in the same directory, which removing an entry purges.
    """
    return MobilityFeedsClient(
        session=async_get_clientsession(hass), cache_dir=cache_dir(hass)
    )


@callback
def async_get_client(hass: HomeAssistant) -> MobilityFeedsClient:
    """Return the client the GBFS entries and their checks share.

    Not for the public catalog: the client keeps it, and its cache with it,
    for as long as Home Assistant runs. It needs no closing: it owns neither
    Home Assistant's session nor a token.
    """
    if (client := hass.data.get(DATA_CLIENT)) is None:
        client = hass.data[DATA_CLIENT] = async_create_client(hass)
    return client
