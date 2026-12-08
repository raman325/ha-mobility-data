"""Tests for polling a GTFS feed's departures and realtime updates."""

import asyncio
from datetime import timedelta
from http import HTTPStatus

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.homeassistant import SERVICE_UPDATE_ENTITY
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.mobility_data.gtfs.const import CONF_TRIP_UPDATES_URL

from . import (
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    serve_schedule,
    setup_feed,
    stop_board,
    trip_updates_message,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

REALTIME = {CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL}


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
