"""Tests for setting up GTFS feeds."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
import sqlite3
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.client import cache_dir
from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_FEED_ID,
    CONF_STATIC_FEED_ID,
    CONF_STATIC_URL,
)
from custom_components.mobility_data.gtfs.feed import async_open_feed
from tests import CATALOG_URL, serve_catalog

from . import LATEST_URL, STATIC_URL, StreamedResponse, gtfs_zip, serve_schedule

RENAMED_AGENCY = (
    "agency_id,agency_name,agency_url,agency_timezone\n"
    "A,Flex Transit Co,https://flex.example,America/Chicago\n"
)


async def test_setup_does_not_wait_for_the_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test the entry loads while its schedule downloads, then opens the feed."""
    serve_catalog(aioclient_mock)
    downloading = asyncio.Event()
    finish = asyncio.Event()

    async def respond(method: str, url: URL, _: Any) -> StreamedResponse:
        downloading.set()
        await finish.wait()
        return StreamedResponse(method, url, gtfs_zip(), None)

    aioclient_mock.head(LATEST_URL)
    aioclient_mock.get(LATEST_URL, side_effect=respond)
    catalog_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(catalog_entry.entry_id)
    await downloading.wait()
    assert catalog_entry.state is ConfigEntryState.LOADED
    assert catalog_entry.runtime_data.static.data_or_none is None

    finish.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    handle = catalog_entry.runtime_data.static.data
    assert [agency.name for agency in handle.agencies] == ["Flex Transit"]


async def test_schedule_retried_until_it_opens(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test a schedule that can't be downloaded is tried again in 15 minutes."""
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert catalog_entry.state is ConfigEntryState.LOADED
    assert not coordinator.last_update_success
    assert coordinator.data_or_none is None

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert [agency.name for agency in coordinator.data.agencies] == ["Flex Transit"]


async def test_schedule_checked_daily(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test the schedule is checked for a new dataset once a day, not sooner."""
    coordinator = init_catalog_entry.runtime_data.static
    handle = coordinator.data
    aioclient_mock.clear_requests()
    serve_schedule(
        aioclient_mock,
        LATEST_URL,
        gtfs_zip({"agency.txt": RENAMED_AGENCY}),
        etag='"v2"',
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert aioclient_mock.call_count == 0

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.data is handle
    assert [agency.name for agency in handle.agencies] == ["Flex Transit Co"]


async def test_failed_check_keeps_the_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test a daily check that fails keeps the schedule it has."""
    coordinator = init_catalog_entry.runtime_data.static
    aioclient_mock.clear_requests()
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert await coordinator.data.get_routes_serving("S1")


async def test_unload_closes_the_feed(
    hass: HomeAssistant, init_catalog_entry: MockConfigEntry
) -> None:
    """Test unloading closes the feed's schedule index."""
    handle = init_catalog_entry.runtime_data.static.data
    assert await handle.get_routes_serving("S1")
    assert await hass.config_entries.async_unload(init_catalog_entry.entry_id)
    assert init_catalog_entry.state is ConfigEntryState.NOT_LOADED
    with pytest.raises(sqlite3.ProgrammingError):
        await handle.get_routes_serving("S1")


async def test_unload_before_the_feed_opened(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test an entry whose feed never opened unloads."""
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert catalog_entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(catalog_entry.entry_id)
    assert catalog_entry.state is ConfigEntryState.NOT_LOADED


async def test_unload_while_the_schedule_downloads(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test unloading during the first download stops it, keeping no index."""
    serve_catalog(aioclient_mock)
    downloading = asyncio.Event()

    async def respond(method: str, url: URL, _: Any) -> StreamedResponse:
        downloading.set()
        await asyncio.Event().wait()
        raise AssertionError  # pragma: no cover

    aioclient_mock.head(LATEST_URL)
    aioclient_mock.get(LATEST_URL, side_effect=respond)
    catalog_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(catalog_entry.entry_id)
    await downloading.wait()
    coordinator = catalog_entry.runtime_data.static
    assert await hass.config_entries.async_unload(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert catalog_entry.state is ConfigEntryState.NOT_LOADED
    assert coordinator.data_or_none is None
    index = cache_dir(hass) / "mdb-1"
    assert not index.exists() or not any(index.iterdir())


async def test_disk_error_is_an_update_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a schedule that can't be written is a failed update, not a crash."""
    serve_schedule(aioclient_mock, LATEST_URL)
    serve_catalog(aioclient_mock)
    # A file where the cache directory goes: the index can't be written.
    cache = cache_dir(hass)
    await hass.async_add_executor_job(cache.parent.mkdir)
    await hass.async_add_executor_job(cache.write_bytes, b"")
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert catalog_entry.state is ConfigEntryState.LOADED
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert "Unexpected error" not in caplog.text


async def test_feed_the_library_refuses_is_an_update_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a feed the library refuses to open is a failed update, not a crash.

    The catalog now lists the feed's id as a GBFS system.
    """
    serve_catalog(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="gbfs-example",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "gbfs-example"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.static
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert "is GBFS" in str(coordinator.last_exception)
    assert "Error fetching Example Bikes data" in caplog.text
    assert "Unexpected error" not in caplog.text


async def test_remove_deletes_the_index(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test removing a GTFS feed deletes its index and no other.

    Removing a GBFS system deletes none.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    url_data = {CONF_FEED_TYPE: FeedType.GTFS, CONF_STATIC_URL: STATIC_URL}
    handle = await async_open_feed(hass, url_data)
    handle.close()
    url_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Flex Transit",
        unique_id=STATIC_URL,
        data={**url_data, CONF_STATIC_FEED_ID: handle.static_feed_id},
    )
    url_entry.add_to_hass(hass)
    gbfs_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: "https://gbfs.example.com"},
    )
    gbfs_entry.add_to_hass(hass)
    catalog_index = cache_dir(hass) / "mdb-1"
    url_index = cache_dir(hass) / handle.static_feed_id

    await hass.config_entries.async_remove(gbfs_entry.entry_id)
    assert catalog_index.is_dir()
    assert url_index.is_dir()

    await hass.config_entries.async_remove(init_catalog_entry.entry_id)
    assert not catalog_index.exists()
    assert url_index.is_dir()

    await hass.config_entries.async_remove(url_entry.entry_id)
    assert not url_index.exists()


def _reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list[Any]:
    return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(LATEST_URL, id="schedule"),
        pytest.param(CATALOG_URL, id="export"),
    ],
)
async def test_refused_catalog_download_is_no_reauth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, refused: str
) -> None:
    """Test a refused schedule or export fails the update without asking for a key.

    Neither download carries the entry's API key, which only its realtime
    feeds take, so a new key couldn't help.
    """
    if refused == LATEST_URL:
        serve_catalog(aioclient_mock)
    aioclient_mock.head(refused, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(refused, status=HTTPStatus.FORBIDDEN)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1", CONF_API_KEY: "k"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.static
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert str(coordinator.last_exception) == (
        f"Error updating the GTFS schedule: {refused} refused the request (403)"
    )
    assert not _reauth_flows(hass, entry)


@pytest.mark.parametrize(
    ("static_url", "reason"),
    [
        pytest.param(STATIC_URL, "refused the request", id="no_credentials"),
        pytest.param(
            "https://rider:secret@transit.example.com/gtfs.zip",
            "refused the credentials in the feed's URL",
            id="credentials",
        ),
    ],
)
async def test_refused_url_schedule_is_no_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    static_url: str,
    reason: str,
) -> None:
    """Test a refused schedule URL fails the update; a URL entry has no reauth.

    The message names the URL without its credentials.
    """
    aioclient_mock.head(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    aioclient_mock.get(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Flex Transit",
        unique_id=STATIC_URL,
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_STATIC_URL: static_url,
            CONF_STATIC_FEED_ID: "static-1",
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.static
    assert entry.state is ConfigEntryState.LOADED
    assert str(coordinator.last_exception) == (
        f"Error updating the GTFS schedule: {STATIC_URL} {reason} (401)"
    )
    assert not _reauth_flows(hass, entry)


async def test_refused_schedule_check_keeps_the_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test a daily check the host refuses fails, keeping the schedule, no reauth."""
    coordinator = init_catalog_entry.runtime_data.static
    aioclient_mock.clear_requests()
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert str(coordinator.last_exception) == (
        f"Error updating the GTFS schedule: {LATEST_URL} refused the request (403)"
    )
    assert await coordinator.data.get_routes_serving("S1")
    assert not _reauth_flows(hass, init_catalog_entry)
