"""Tests for the clients of the integration."""

from pathlib import Path

from homeassistant.core import HomeAssistant

from custom_components.mobility_data.client import (
    async_create_client,
    async_get_client,
    cache_dir,
)


async def test_cache_dir(hass: HomeAssistant) -> None:
    """Test schedules are indexed in the integration's storage directory."""
    assert cache_dir(hass) == Path(hass.config.config_dir, ".storage", "mobility_data")


async def test_create_client(hass: HomeAssistant) -> None:
    """Test each new client indexes in the cache directory."""
    client = async_create_client(hass)
    assert client is not async_create_client(hass)
    assert client.cache_dir == cache_dir(hass)


async def test_shared_client(hass: HomeAssistant) -> None:
    """Test the shared client is made once, indexing in the cache directory."""
    client = async_get_client(hass)
    assert client is async_get_client(hass)
    assert client.cache_dir == cache_dir(hass)
