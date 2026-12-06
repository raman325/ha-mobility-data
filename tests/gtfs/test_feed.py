"""Tests for opening GTFS feeds."""

from http import HTTPStatus

from aiomobilitydatabase import EntityType
from aiomobilitydatabase.feeds import (
    SourceConnectionError,
    StaticBuildPhase,
    StaticBuildProgress,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import CONF_FEED_TYPE, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_FEED_ID,
    CONF_SERVICE_ALERTS_URL,
    CONF_STATIC_URL,
)
from custom_components.mobility_data.gtfs.feed import async_open_feed
from tests import serve_catalog

from . import ALERTS_URL, LATEST_URL, STATIC_URL, alerts_message, serve_schedule

CATALOG_DATA = {CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"}
URL_DATA = {
    CONF_FEED_TYPE: FeedType.GTFS,
    CONF_STATIC_URL: STATIC_URL,
    CONF_SERVICE_ALERTS_URL: ALERTS_URL,
}


async def test_open_catalog_feed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a catalog feed opens its latest dataset and its realtime feeds."""
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    handle = await async_open_feed(hass, CATALOG_DATA)
    try:
        assert handle.static_feed_id == "mdb-1"
        assert [agency.name for agency in handle.agencies] == ["Flex Transit"]
        assert [feed.id for feed in handle.rt_feeds] == ["mdb-2"]
    finally:
        handle.close()


async def test_open_catalog_feed_with_api_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the API key goes where the catalog says its realtime feed takes it."""
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    aioclient_mock.get(f"{ALERTS_URL}?key=secret", content=alerts_message("Detour"))
    handle = await async_open_feed(hass, {**CATALOG_DATA, CONF_API_KEY: "secret"})
    try:
        assert [alert.header for alert in await handle.get_alerts()] == ["Detour"]
    finally:
        handle.close()


async def test_open_url_feed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed added by URL opens its schedule and only the realtime URLs given."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(ALERTS_URL, content=alerts_message("Detour"))
    handle = await async_open_feed(hass, URL_DATA)
    try:
        assert handle.static_feed_id.startswith("url-")
        assert [feed.entity_types for feed in handle.rt_feeds] == [
            (EntityType.SERVICE_ALERTS,)
        ]
        assert [alert.header for alert in await handle.get_alerts()] == ["Detour"]
    finally:
        handle.close()


async def test_open_reports_progress(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the download and the indexing report their progress."""
    serve_schedule(aioclient_mock, STATIC_URL)
    progress: list[StaticBuildProgress] = []
    handle = await async_open_feed(hass, URL_DATA, progress.append)
    handle.close()
    assert [update.phase for update in progress][0] is StaticBuildPhase.DOWNLOAD
    assert progress[-1].phase is StaticBuildPhase.INDEX


async def test_failed_realtime_feed_is_skipped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a realtime feed that fails leaves its layer empty instead of raising."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(ALERTS_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    handle = await async_open_feed(hass, URL_DATA)
    try:
        assert await handle.get_alerts() == []
        assert isinstance(
            handle.realtime_errors[EntityType.SERVICE_ALERTS], SourceConnectionError
        )
    finally:
        handle.close()


async def test_realtime_calls_share_a_download(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test realtime calls within 30 seconds of a download share it."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(ALERTS_URL, content=alerts_message("Detour"))
    handle = await async_open_feed(hass, URL_DATA)
    try:
        await handle.get_alerts()
        await handle.get_alerts()
    finally:
        handle.close()
    assert [url for _, url, _, _ in aioclient_mock.mock_calls].count(
        URL(ALERTS_URL)
    ) == 1
