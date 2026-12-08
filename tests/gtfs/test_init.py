"""Tests for setting up GTFS feeds."""

import asyncio
from datetime import timedelta
import gc
from http import HTTPStatus
import sqlite3
from typing import Any
from unittest.mock import patch

import aiohttp
from aiomobilitydatabase.feeds import (
    PublicCatalog,
    PublicCatalogParseError,
    SourceConnectionError,
    StaticDataInterruptedError,
)
from aiomobilitydatabase.feeds._catalog_csv import CatalogRows
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.client import cache_dir
from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_FEED_ID,
    CONF_STATIC_FEED_ID,
    CONF_STATIC_URL,
    STATIC_RETRY_INTERVAL,
    STATIC_UPDATE_INTERVAL,
)
from custom_components.mobility_data.gtfs.feed import async_open_feed
from tests import CATALOG_URL, serve_catalog

from . import (
    LATEST_URL,
    NOW,
    STATIC_URL,
    StreamedResponse,
    gtfs_zip,
    serve_schedule,
    setup_feed,
    stop_board,
    url_feed,
)

# A hosted copy's URL the library refuses before any request.
MALFORMED_LATEST_URL = "ftp://files.mobilitydatabase.org/mdb-1/latest.zip"

RENAMED_AGENCY = (
    "agency_id,agency_name,agency_url,agency_timezone\n"
    "A,Flex Transit Co,https://flex.example,America/Chicago\n"
)


def _feed_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    """Return the entry's issue that its schedule fails lastingly, if raised."""
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"feed_unavailable_{entry.entry_id}"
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
    serve_catalog(aioclient_mock)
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


async def test_check_follows_a_moved_hosted_copy(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test the daily check revalidates the hosted copy where the catalog lists it.

    The catalog moved mdb-1's latest dataset: the new one is read there, not
    at the old address.
    """
    moved = "https://files.mobilitydatabase.org/mdb-1/moved/latest.zip"
    coordinator = init_catalog_entry.runtime_data.static
    handle = coordinator.data
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN).replace(LATEST_URL, moved),
        headers={"ETag": '"v2"', "Cache-Control": "max-age=3600"},
    )
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    serve_schedule(
        aioclient_mock, moved, gtfs_zip({"agency.txt": RENAMED_AGENCY}), etag='"v2"'
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert coordinator.data is handle
    assert [agency.name for agency in handle.agencies] == ["Flex Transit Co"]
    assert LATEST_URL not in [str(call[1]) for call in aioclient_mock.mock_calls]


async def test_check_keeps_no_catalog(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test the daily check lets the parsed catalog export go once it's done.

    As the open does: the copy in the cache directory serves the next one.
    """
    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.runtime_data.static.last_update_success
    assert CATALOG_URL in [str(call[1]) for call in aioclient_mock.mock_calls]
    gc.collect()
    assert not [obj for obj in gc.get_objects() if isinstance(obj, CatalogRows)]


async def test_failed_check_keeps_the_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test a daily check that fails keeps the schedule it has.

    A failing download passes: it's tried again in 15 minutes, no issue.
    """
    coordinator = init_catalog_entry.runtime_data.static
    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert await coordinator.data.get_routes_serving("S1")
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, init_catalog_entry) is None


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

    The catalog now lists the feed's id as a GBFS system, which lasts: the
    issue is raised and the feed is tried again daily.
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
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": "Example Bikes",
        "reason": "The catalog now lists the feed as another kind of feed",
    }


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
    feeds take, so a new key couldn't help. The refusal lasts: the issue is
    raised instead.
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
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {
        "name": "Example Transit – Buses",
        "reason": f"{refused} refused the request (403)",
    }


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
    assert _feed_issue(hass, entry) is not None


async def test_refused_schedule_check_keeps_the_schedule(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_catalog_entry: MockConfigEntry,
) -> None:
    """Test a daily check the host refuses fails, keeping the schedule, no reauth."""
    coordinator = init_catalog_entry.runtime_data.static
    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert str(coordinator.last_exception) == (
        f"Error updating the GTFS schedule: {LATEST_URL} refused the request (403)"
    )
    assert await coordinator.data.get_routes_serving("S1")
    assert not _reauth_flows(hass, init_catalog_entry)
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert _feed_issue(hass, init_catalog_entry) is not None


async def test_vanished_catalog_feed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed the catalog no longer lists raises the issue, tried daily."""
    serve_catalog(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Ferries",
        unique_id="mdb-9",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-9"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.static
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": "Example Transit – Ferries",
        "reason": "The catalog no longer lists the feed",
    }


async def test_feed_id_now_realtime_is_not_listed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test an id the catalog now lists as a GTFS Realtime feed isn't opened.

    The entry was added for a schedule feed: the open decides as the daily
    check does, so the feed is listed as another kind (lasting) and the
    schedule that realtime feed references isn't downloaded.
    """
    serve_catalog(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Alerts",
        unique_id="mdb-2",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-2"},
    )
    await setup_feed(hass, entry)
    coordinator = entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert [str(call[1]) for call in aioclient_mock.mock_calls] == [CATALOG_URL]
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders["reason"] == (
        "The catalog now lists the feed as another kind of feed"
    )


async def test_lost_hosted_copy(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test a feed without a hosted copy raises the issue until it opens.

    It is tried daily, not every 15 minutes; the issue goes away when the
    catalog lists a copy again and the feed opens.
    """
    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN).replace(LATEST_URL, ""),
        headers={"ETag": '"v0"', "Cache-Control": "no-cache"},
    )
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert str(coordinator.last_exception) == (
        "Error updating the GTFS schedule: The feed has no hosted static dataset"
    )
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert _feed_issue(hass, catalog_entry) is not None

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert aioclient_mock.call_count == 0

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=24))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None


async def test_malformed_hosted_copy_lasts(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test a hosted copy's URL the library refuses to fetch raises the issue.

    The refusal comes before any request and lasts until the catalog
    changes, as the daily check decides: tried daily, not every 15 minutes.
    """
    aioclient_mock.get(
        CATALOG_URL,
        text=load_fixture("feeds_v2.csv", DOMAIN).replace(
            LATEST_URL, MALFORMED_LATEST_URL
        ),
        headers={"ETag": '"v0"', "Cache-Control": "max-age=3600"},
    )
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert [str(call[1]) for call in aioclient_mock.mock_calls] == [CATALOG_URL]
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, catalog_entry)
    assert issue is not None
    assert issue.translation_placeholders["reason"] == (
        "Refusing to fetch hosted GTFS dataset URL: unsupported URL scheme"
    )


async def test_unreachable_hosted_copy_passes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test a hosted copy that can't be reached is tried again in 15 minutes.

    The failure has no HTTP status either, but the URL is one the library
    fetches: it passes, no issue.
    """
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, exc=aiohttp.ClientConnectionError())
    aioclient_mock.get(LATEST_URL, exc=aiohttp.ClientConnectionError())
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert isinstance(coordinator.last_exception.__cause__, SourceConnectionError)
    assert coordinator.last_exception.__cause__.status is None
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None


async def test_interrupted_build_is_retried_soon(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test an interrupted build passes: tried again in 15 minutes, no issue.

    It is a missing hosted copy too, of the kind that passes.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    catalog_entry.add_to_hass(hass)
    with patch(
        "custom_components.mobility_data.gtfs.coordinator.async_open_feed",
        side_effect=StaticDataInterruptedError("The static index build was purged"),
    ):
        await hass.config_entries.async_setup(catalog_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = catalog_entry.runtime_data.static
    assert str(coordinator.last_exception) == (
        "Error updating the GTFS schedule: The static index build was purged"
    )
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success


@pytest.mark.freeze_time(NOW)
async def test_lasting_check_failure_keeps_the_boards(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a daily check failing lastingly raises the issue, keeping the boards.

    The boards read the schedule the feed has; the next check that succeeds
    deletes the issue.
    """
    serve_schedule(aioclient_mock, STATIC_URL, etag='"v1"')
    entry = url_feed(stop_board("main_st", "Main St", ["S1"]))
    await setup_feed(hass, entry)

    aioclient_mock.clear_requests()
    aioclient_mock.head(STATIC_URL, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(STATIC_URL, status=HTTPStatus.FORBIDDEN)
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.static
    assert not coordinator.last_update_success
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert _feed_issue(hass, entry) is not None
    state = hass.states.get("sensor.main_st_next_departure")
    assert state.state != STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL, etag='"v1"')
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert _feed_issue(hass, entry) is None


async def test_unreadable_schedule_lasts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a schedule that can't be read raises the issue, tried daily.

    The dataset stays broken until the producer publishes another, so
    trying again in 15 minutes doesn't help.
    """
    serve_schedule(aioclient_mock, STATIC_URL, b"not a zip")
    entry = url_feed()
    await setup_feed(hass, entry)
    coordinator = entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders["reason"].startswith(
        "The schedule can't be read: "
    )


@pytest.mark.freeze_time(NOW)
async def test_unreadable_new_schedule_keeps_the_boards(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new dataset that can't be read keeps the old schedule.

    The issue is raised and the feed is checked daily; once the producer
    publishes a readable dataset, the next check deletes the issue.
    """
    serve_schedule(aioclient_mock, STATIC_URL, etag='"v1"')
    entry = url_feed(stop_board("main_st", "Main St", ["S1"]))
    await setup_feed(hass, entry)
    coordinator = entry.runtime_data.static
    handle = coordinator.data

    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL, b"not a zip", etag='"v2"')
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    assert coordinator.data is handle
    assert _feed_issue(hass, entry) is not None
    state = hass.states.get("sensor.main_st_next_departure")
    assert state.state != STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL, etag='"v3"')
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert _feed_issue(hass, entry) is None


async def test_unreadable_catalog_schedule_lasts(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test a catalog feed's hosted dataset that can't be read lasts.

    The export reads, so the dataset is what's broken: the issue is raised
    and the feed is tried daily.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, b"not a zip")
    await setup_feed(hass, catalog_entry)
    coordinator = catalog_entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, catalog_entry)
    assert issue is not None
    assert issue.translation_placeholders["reason"].startswith(
        "The schedule can't be read: "
    )


async def test_unreadable_export_at_open_passes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test an export that can't be read passes when the feed opens.

    MobilityData republishes it: no issue, and the feed is tried again in
    15 minutes, opening once the export reads.
    """
    aioclient_mock.get(CATALOG_URL, text="not an export")
    await setup_feed(hass, catalog_entry)
    coordinator = catalog_entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success


@pytest.mark.parametrize("url", [CATALOG_URL, None])
async def test_export_released_while_opening_passes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    catalog_entry: MockConfigEntry,
    url: str | None,
) -> None:
    """Test an export error raised while the feed opens passes.

    The library raises the export's own parse error, whatever it names: it
    is the export's, not the schedule's, so there's no issue and the feed
    is tried again in 15 minutes.
    """
    serve_catalog(aioclient_mock)
    with patch.object(
        PublicCatalog,
        "get_transit_feed",
        side_effect=PublicCatalogParseError(
            "Public catalog export was released while being read; try again",
            url=url,
        ),
    ):
        await setup_feed(hass, catalog_entry)
    coordinator = catalog_entry.runtime_data.static
    assert coordinator.data_or_none is None
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None


@pytest.mark.freeze_time(NOW)
async def test_unreadable_export_at_check_passes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    catalog_entry: MockConfigEntry,
) -> None:
    """Test an export that can't be read at the daily check passes.

    The schedule is kept, with no issue, and tried again in 15 minutes.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    await setup_feed(hass, catalog_entry)
    coordinator = catalog_entry.runtime_data.static
    handle = coordinator.data

    aioclient_mock.clear_requests()
    aioclient_mock.get(CATALOG_URL, text="not an export", headers={"ETag": '"v2"'})
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert coordinator.data is handle
    assert coordinator.update_interval == STATIC_RETRY_INTERVAL
    assert _feed_issue(hass, catalog_entry) is None


def _changed_catalog(feeds: str, old: str, new: str) -> str:
    """Return the catalog export with one change to a row."""
    assert old in feeds
    return feeds.replace(old, new)


@pytest.mark.freeze_time(NOW)
@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        pytest.param(
            "mdb-1,gtfs,",
            "mdb-0,gtfs,",
            "The catalog no longer lists the feed",
            id="delisted",
        ),
        pytest.param(
            "mdb-1,gtfs,",
            "mdb-1,gbfs,",
            "The catalog now lists the feed as another kind of feed",
            id="gbfs",
        ),
        pytest.param(
            "mdb-1,gtfs,,",
            "mdb-1,gtfs_rt,vp,",
            "The catalog now lists the feed as another kind of feed",
            id="realtime",
        ),
        pytest.param(
            LATEST_URL, "", "The feed has no hosted static dataset", id="no_copy"
        ),
        pytest.param(
            LATEST_URL,
            MALFORMED_LATEST_URL,
            "Refusing to fetch hosted GTFS dataset URL: unsupported URL scheme",
            id="malformed_copy",
        ),
    ],
)
async def test_check_finds_the_catalog_dropped_the_feed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    old: str,
    new: str,
    reason: str,
) -> None:
    """Test a daily check reads the catalog first: a dropped feed lasts.

    The issue is raised and the schedule isn't checked; the boards keep the
    schedule they have, and the feed is tried daily. When the catalog lists
    the feed and its copy again, the next check deletes the issue.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"},
        subentries_data=(stop_board("main_st", "Main St", ["S1"]),),
    )
    await setup_feed(hass, entry)
    coordinator = entry.runtime_data.static

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        CATALOG_URL,
        text=_changed_catalog(load_fixture("feeds_v2.csv", DOMAIN), old, new),
        headers={"ETag": '"v2"'},
    )
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert [str(call[1]) for call in aioclient_mock.mock_calls] == [CATALOG_URL]
    assert coordinator.update_interval == STATIC_UPDATE_INTERVAL
    issue = _feed_issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": "Example Transit – Buses",
        "reason": reason,
    }
    state = hass.states.get("sensor.main_st_next_departure")
    assert state.state != STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert _feed_issue(hass, entry) is None
