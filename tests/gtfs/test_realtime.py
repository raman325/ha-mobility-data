"""Tests for polling a GTFS feed's departures and realtime updates."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
import logging
from unittest.mock import patch

from aiomobilitydatabase import EntityType
from aiomobilitydatabase.feeds import (
    FeedParseError,
    SourceAuthenticationError,
    TransitFeedHandle,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.homeassistant import SERVICE_UPDATE_ENTITY
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_FEED_ID,
    CONF_TRIP_UPDATES_URL,
)
from tests import serve_catalog

from . import (
    ALERTS_URL,
    LATEST_URL,
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    alerts_message,
    serve_schedule,
    setup_feed,
    stop_board,
    trip_updates_message,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

REALTIME = {CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL}

# Lakeside Transit (mdb-4 in feeds_v2.csv) is the fixture feed again, with
# two trip updates feeds (mdb-5, mdb-6) that the catalog lists without an API
# key.
LAKESIDE_LATEST_URL = "https://files.mobilitydatabase.org/mdb-4/latest.zip"
LAKESIDE_TRIP_UPDATES_URL = "https://lakeside.example.com/trip-updates.pb"
LAKESIDE_RAIL_TRIP_UPDATES_URL = "https://lakeside.example.com/rail-trip-updates.pb"
# Another origin mdb-1's service alerts can redirect to.
OTHER_ALERTS_URL = "https://cdn.transit.example.com/alerts.pb"


def _requests(aioclient_mock: AiohttpClientMocker, url: str) -> int:
    """Return how many requests were made to a URL."""
    return sum(1 for call in aioclient_mock.mock_calls if call[1] == URL(url))


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move time on and run what was due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_polled_every_minute_with_realtime(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a feed with realtime is polled every minute.

    Polls are seen in the board's state being reported: freezing time doesn't
    expire the library's realtime downloads, which it times by the monotonic
    clock.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    # Depot's first departure is 22 minutes away.
    await setup_feed(hass, url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME))
    assert _requests(aioclient_mock, TRIP_UPDATES_URL) == 1
    reported = hass.states.get("sensor.depot_next_departure").last_reported

    await _tick(hass, freezer, timedelta(seconds=58))
    assert hass.states.get("sensor.depot_next_departure").last_reported == reported
    await _tick(hass, freezer, timedelta(seconds=3))
    assert hass.states.get("sensor.depot_next_departure").last_reported > reported


async def test_polled_every_5_minutes_without_realtime(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a feed without realtime is polled every 5 minutes."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(stop_board("depot", "Depot", ["S2"])))
    reported = hass.states.get("sensor.depot_next_departure").last_reported

    await _tick(hass, freezer, timedelta(minutes=4, seconds=58))
    assert hass.states.get("sensor.depot_next_departure").last_reported == reported
    await _tick(hass, freezer, timedelta(seconds=3))
    assert hass.states.get("sensor.depot_next_departure").last_reported > reported


async def test_nothing_fetched_without_boards(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test trip updates aren't fetched while the feed has no boards."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    await setup_feed(hass, url_feed(**REALTIME))
    await _tick(hass, freezer, timedelta(minutes=1, seconds=1))
    assert _requests(aioclient_mock, TRIP_UPDATES_URL) == 0


async def test_unload_ends_a_running_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading ends a poll still waiting, before the feed closes.

    The poll here is an update of the board asked for by hand, whose task
    unloading doesn't cancel; left running, it would read the closed feed.
    """
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    serve_schedule(aioclient_mock, STATIC_URL)
    # The first poll's download fails, so the next one downloads again.
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    entry = url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME)
    await setup_feed(hass, entry)
    requested = asyncio.Event()
    respond = asyncio.Event()

    async def stall(method: str, url: URL, data: object) -> AiohttpClientMockResponse:
        requested.set()
        await respond.wait()
        return AiohttpClientMockResponse(method, url, content=trip_updates_message())

    aioclient_mock.clear_requests()
    aioclient_mock.get(TRIP_UPDATES_URL, side_effect=stall)
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        SERVICE_UPDATE_ENTITY,
        {ATTR_ENTITY_ID: "sensor.depot_next_departure"},
    )
    await requested.wait()

    assert await hass.config_entries.async_unload(entry.entry_id)
    respond.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Unexpected error" not in caplog.text


async def test_unload_leaves_a_waiting_caller_running(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading ends a poll's reads, not the caller waiting on the poll.

    Here the caller is a blocking update of the board: it returns once the
    poll ends, instead of being cancelled with it.
    """
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    serve_schedule(aioclient_mock, STATIC_URL)
    # The first poll's download fails, so the next one downloads again.
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    entry = url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME)
    await setup_feed(hass, entry)
    requested = asyncio.Event()
    respond = asyncio.Event()

    async def stall(method: str, url: URL, data: object) -> AiohttpClientMockResponse:
        requested.set()
        await respond.wait()
        return AiohttpClientMockResponse(method, url, content=trip_updates_message())

    aioclient_mock.clear_requests()
    aioclient_mock.get(TRIP_UPDATES_URL, side_effect=stall)
    update = hass.async_create_task(
        hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            SERVICE_UPDATE_ENTITY,
            {ATTR_ENTITY_ID: "sensor.depot_next_departure"},
            blocking=True,
        )
    )
    await requested.wait()

    assert await hass.config_entries.async_unload(entry.entry_id)
    respond.set()
    await update
    assert not update.cancelled()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Unexpected error" not in caplog.text


async def test_realtime_down_and_back_logged_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test realtime going down, and coming back, is each logged once.

    Meanwhile the board shows the schedule.
    """
    caplog.set_level(logging.INFO)
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    await setup_feed(hass, url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME))
    await _tick(hass, freezer, timedelta(seconds=61))
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )
    assert caplog.text.count("Trip updates of Flex Transit are unavailable") == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    await _tick(hass, freezer, timedelta(seconds=61))
    await _tick(hass, freezer, timedelta(seconds=61))
    assert caplog.text.count("Trip updates of Flex Transit are unavailable") == 1
    assert caplog.text.count("Trip updates of Flex Transit are back") == 1


async def test_refused_api_key_starts_reauth(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test realtime refusing a catalog feed's API key asks for a new one.

    The poll fails, and no repair issue is raised: a new key fixes it.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    aioclient_mock.get(ALERTS_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_FEED_ID: "mdb-1",
            CONF_API_KEY: "old",
        },
    )
    await setup_feed(hass, entry)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["context"]["entry_id"] == entry.entry_id
    assert not entry.runtime_data.realtime.last_update_success
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )


async def test_realtime_needing_a_key_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test realtime added by URL that wants a key raises a repair issue.

    The schedule is shown meanwhile, and the issue goes once realtime works.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.FORBIDDEN)
    entry = url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME)
    await setup_feed(hass, entry)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_placeholders == {"name": "Flex Transit"}
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    await _tick(hass, freezer, timedelta(seconds=61))
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )


async def test_removing_the_feed_deletes_its_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test removing a feed whose realtime wants a key deletes the issue."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.FORBIDDEN)
    entry = url_feed(stop_board("depot", "Depot", ["S2"]), **REALTIME)
    await setup_feed(hass, entry)
    assert issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    await hass.config_entries.async_remove(entry.entry_id)
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )


def _lakeside_entry() -> MockConfigEntry:
    """Return Lakeside Transit added from the catalog, with Depot's board."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Lakeside Transit – Buses",
        unique_id="mdb-4",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-4"},
        subentries_data=[stop_board("depot", "Depot", ["S2"])],
    )


@pytest.mark.parametrize("status", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN])
async def test_catalog_realtime_needing_a_key_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    status: HTTPStatus,
) -> None:
    """Test a catalog feed's realtime wanting a key it isn't listed with.

    No key would reach it, so none is asked for: a repair issue is raised
    instead, the schedule is shown meanwhile, and the issue goes once
    realtime works.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LAKESIDE_LATEST_URL)
    aioclient_mock.get(LAKESIDE_TRIP_UPDATES_URL, status=status)
    aioclient_mock.get(LAKESIDE_RAIL_TRIP_UPDATES_URL, content=trip_updates_message())
    entry = _lakeside_entry()
    await setup_feed(hass, entry)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_placeholders == {"name": "Lakeside Transit – Buses"}
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(LAKESIDE_TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(LAKESIDE_RAIL_TRIP_UPDATES_URL, content=trip_updates_message())
    await _tick(hass, freezer, timedelta(seconds=61))
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )


async def test_refusal_among_failing_sources(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a source's refusal counts while another of its layer fails after it.

    The layer's error is only the last failing source's, here the rail feed's
    server error; the refusal is still found, by source.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LAKESIDE_LATEST_URL)
    aioclient_mock.get(LAKESIDE_TRIP_UPDATES_URL, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(
        LAKESIDE_RAIL_TRIP_UPDATES_URL, status=HTTPStatus.INTERNAL_SERVER_ERROR
    )
    entry = _lakeside_entry()
    await setup_feed(hass, entry)
    handle = entry.runtime_data.static.data
    assert not isinstance(
        handle.realtime_errors[EntityType.TRIP_UPDATES], SourceAuthenticationError
    )
    assert issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_realtime_url_credentials_refused(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test credentials in a realtime URL being refused fail the poll.

    A feed added by its URLs has no reauth: a repair issue says to add it
    again, and the board is unavailable meanwhile.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = url_feed(
        stop_board("depot", "Depot", ["S2"]),
        **{
            CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL.replace(
                "https://", "https://rider:secret@"
            )
        },
    )
    await setup_feed(hass, entry)
    assert issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.depot_next_departure").state == STATE_UNAVAILABLE
    assert (
        f"Error reading departures: {TRIP_UPDATES_URL} refused the credentials in "
        "the feed's URL (401)"
    ) in caplog.text
    assert "secret" not in caplog.text


async def test_realtime_url_credentials_refused_until_answered(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test refused URL credentials fail polls that don't fetch the source too.

    The source counts as refusing until it answers again, so a poll whose
    reads didn't need it still fails, and the issue stays.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = url_feed(
        stop_board("depot", "Depot", ["S2"]),
        **{
            CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL.replace(
                "https://", "https://rider:secret@"
            )
        },
    )
    await setup_feed(hass, entry)
    with patch.object(TransitFeedHandle, "get_arrivals", return_value=[[]]):
        await _tick(hass, freezer, timedelta(seconds=61))
    assert not entry.runtime_data.realtime.last_update_success
    assert hass.states.get("sensor.depot_next_departure").state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )


async def test_catalog_feed_without_a_key_asks_for_one(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test realtime that takes a key asks for one the feed was added without.

    The catalog can start listing a key for a feed added without one. The
    schedule is shown meanwhile, no repair issue is raised, and the key
    entered is kept.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    aioclient_mock.get(ALERTS_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"},
        subentries_data=[stop_board("depot", "Depot", ["S2"])],
    )
    await setup_feed(hass, entry)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_api_key"
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    aioclient_mock.get(ALERTS_URL, content=alerts_message())
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_API_KEY: "new"}
    )
    # The key is checked while the schedule builds.
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data[CONF_API_KEY] == "new"
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_schedule_unreadable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the board is unavailable while its departures can't be read."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(stop_board("depot", "Depot", ["S2"])))
    with patch.object(
        TransitFeedHandle,
        "get_arrivals",
        side_effect=FeedParseError("The schedule index is damaged"),
    ):
        await _tick(hass, freezer, timedelta(minutes=5, seconds=1))
        assert hass.states.get("sensor.depot_next_departure").state == (
            STATE_UNAVAILABLE
        )
    assert "Error reading departures: The schedule index is damaged" in caplog.text
    await _tick(hass, freezer, timedelta(minutes=5, seconds=1))
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )


async def test_stored_key_shed_by_a_redirect(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stored key a redirect sheds raises the issue, never a reauth.

    The service alerts redirect to another origin, which the key isn't sent
    to, and that refuses the request: a new key can't help, so none is
    asked for, the schedule is shown, and the issue stays until the source
    answers.
    """
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL)
    aioclient_mock.get(
        ALERTS_URL, status=HTTPStatus.FOUND, headers={"Location": OTHER_ALERTS_URL}
    )
    aioclient_mock.get(OTHER_ALERTS_URL, status=HTTPStatus.UNAUTHORIZED)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_FEED_ID: "mdb-1",
            CONF_API_KEY: "good",
        },
        subentries_data=[stop_board("depot", "Depot", ["S2"])],
    )
    await setup_feed(hass, entry)
    error = entry.runtime_data.static.data.realtime_source_errors["mdb-2"]
    assert isinstance(error, SourceAuthenticationError)
    assert not error.credentials_sent
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
    assert hass.states.get("sensor.depot_next_departure").state == (
        "2026-12-07T14:20:00+00:00"
    )

    await _tick(hass, freezer, timedelta(seconds=61))
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert entry.runtime_data.realtime.last_update_success

    aioclient_mock.clear_requests()
    aioclient_mock.get(ALERTS_URL, content=alerts_message())
    await _tick(hass, freezer, timedelta(seconds=61))
    assert not issue_registry.async_get_issue(
        DOMAIN, f"realtime_auth_required_{entry.entry_id}"
    )
