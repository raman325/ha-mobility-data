"""Tests for the clients of the integration."""

from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.client import (
    async_create_client,
    async_get_client,
    cache_dir,
)


async def test_cache_dir(hass: HomeAssistant) -> None:
    """Test schedules are indexed in Home Assistant's cache, left out of backups."""
    assert cache_dir(hass) == Path(hass.config.config_dir, ".cache", "mobility_data")


async def test_create_client(hass: HomeAssistant) -> None:
    """Test each new client indexes in the cache directory."""
    client = async_create_client(hass)
    assert client is not async_create_client(hass)
    assert client.cache_dir == cache_dir(hass)
    # Closing a client leaves Home Assistant's session open.
    await client.close()
    assert not async_get_clientsession(hass).closed


async def test_shared_client(hass: HomeAssistant) -> None:
    """Test the shared client is made once, indexing in the cache directory."""
    client = async_get_client(hass)
    assert client is async_get_client(hass)
    assert client.cache_dir == cache_dir(hass)
