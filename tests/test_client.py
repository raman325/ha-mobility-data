"""Tests for the clients of the integration."""

from pathlib import Path

from aiomobilitydatabase.feeds import FeedParseError
from aiomobilitydatabase.feeds.const import PROD_PUBLIC_CATALOG_URL
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobility_data.client import (
    async_create_client,
    async_get_client,
    cache_dir,
    url_without_credentials,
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


async def test_client_reads_the_default_export(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a client's export errors name the library's default export.

    The GTFS feeds tell an unreadable export apart by that url.
    """
    aioclient_mock.get(PROD_PUBLIC_CATALOG_URL, text="not an export")
    client = async_create_client(hass)
    try:
        with pytest.raises(FeedParseError) as err:
            await client.public_catalog.get_gtfs_feed("mdb-1")
    finally:
        await client.close()
    assert err.value.url == PROD_PUBLIC_CATALOG_URL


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


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://rider:secret@h.example/a?b#c", "https://h.example/a?b#c"),
        ("https://rider@H.EXAMPLE:443", "https://H.EXAMPLE:443"),
        ("https://a@b:c@h.example?d", "https://h.example?d"),
        ("https://h.example/a@b?c@d#e@f", "https://h.example/a@b?c@d#e@f"),
        ("https://h.example/gtfs.zip", "https://h.example/gtfs.zip"),
    ],
    ids=["path", "no_path", "at_in_userinfo", "at_after_host", "none"],
)
def test_url_without_credentials(url: str, shown: str) -> None:
    """Test only a URL's credentials go, leaving the rest as entered."""
    assert url_without_credentials(url) == shown
