"""The Mobility Database client the integration shares."""

from aiomobilitydatabase.feeds import MobilityFeedsClient

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATA_CLIENT: HassKey[MobilityFeedsClient] = HassKey(f"{DOMAIN}_client")


@callback
def async_get_client(hass: HomeAssistant) -> MobilityFeedsClient:
    """Return the client every flow and entry shares.

    Its public catalog keeps the export cached between searches. It needs no
    closing: it owns neither Home Assistant's session nor a token.
    """
    if (client := hass.data.get(DATA_CLIENT)) is None:
        client = hass.data[DATA_CLIENT] = MobilityFeedsClient(
            session=async_get_clientsession(hass)
        )
    return client
