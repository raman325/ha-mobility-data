"""GBFS systems: shared bikes, scooters, mopeds and cars."""

from aiomobilitydatabase.feeds import MobilityFeedsError

from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

from custom_components.mobility_data.client import failure_text, url_without_credentials
from custom_components.mobility_data.const import DOMAIN

from .area import AreaVehicles
from .const import SUBENTRY_TYPE_AREA
from .coordinator import GbfsConfigEntry, GbfsCoordinator
from .system import async_open_system


async def async_setup_gbfs_entry(hass: HomeAssistant, entry: GbfsConfigEntry) -> None:
    """Read the system, fetch its first data and keep the coordinator."""
    try:
        feed = await async_open_system(hass, entry.data[CONF_URL])
        system = await feed.get_system_info()
    except MobilityFeedsError as err:
        raise ConfigEntryNotReady(
            f"Error reading GBFS system: {failure_text(err)}"
        ) from err
    if system.system_id != entry.unique_id:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="system_changed",
            translation_placeholders={
                # Shown and logged: without the credentials it may carry.
                "url": url_without_credentials(entry.data[CONF_URL]),
                "system_id": system.system_id,
                "expected_system_id": str(entry.unique_id),
            },
        )
    coordinator = GbfsCoordinator(hass, entry, feed, system)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    # Before the platforms: their area entities read the rankings.
    for subentry_id, subentry in entry.subentries.items():
        if subentry.subentry_type == SUBENTRY_TYPE_AREA:
            area = coordinator.areas[subentry_id] = AreaVehicles(hass, entry, subentry)
            area.async_start()
