"""GBFS systems: shared bikes, scooters, mopeds and cars."""

from aiomobilitydatabase.feeds import MobilityFeedsClient, MobilityFeedsError

from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .coordinator import GbfsConfigEntry, GbfsCoordinator


async def async_setup_gbfs_entry(hass: HomeAssistant, entry: GbfsConfigEntry) -> None:
    """Read the system, fetch its first data and keep the coordinator."""
    client = MobilityFeedsClient(session=async_get_clientsession(hass))
    try:
        feed = await client.get_gbfs_feed_from_url(entry.data[CONF_URL])
        system = await feed.get_system_info()
    except MobilityFeedsError as err:
        raise ConfigEntryNotReady(f"Error reading GBFS system: {err}") from err
    coordinator = GbfsCoordinator(hass, entry, feed, system)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
