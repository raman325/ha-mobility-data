"""Tests for the clients of the integration."""

from pathlib import Path

from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.client import (
    async_create_client,
    async_get_client,
    cache_dir,
)

from .gtfs import STATIC_URL, serve_schedule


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


async def test_client_opens_a_gtfs_schedule(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a client downloads and indexes a schedule into the cache directory."""
    serve_schedule(aioclient_mock, STATIC_URL)
    client = async_create_client(hass)
    handle = await client.get_transit_feed_from_urls(STATIC_URL)
    await client.close()
    try:
        assert [agency.name for agency in handle.agencies] == ["Flex Transit"]
        assert (cache_dir(hass) / handle.static_feed_id / "static.db").is_file()
    finally:
        handle.close()
