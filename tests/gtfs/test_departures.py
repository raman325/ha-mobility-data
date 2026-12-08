"""Tests for the departure sensors of stop boards and trips."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from aiomobilitydatabase.feeds import ArrivalsQuery, TransitFeedHandle
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.mobility_data.gtfs.const import CONF_TRIP_UPDATES_URL

from . import (
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    serve_schedule,
    setup_feed,
    stop_board,
    trip,
    trip_updates_message,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

MAIN_ST_BOARD = stop_board("main_st", "Main St", ["S1"])
CENTRAL_EXPRESS_BOARD = stop_board(
    "central", "Central Station", ["C1", "C2"], route_ids=["EXP"]
)
# LOC1 reaches both platforms from Main St, LOC2 only platform 2.
MAIN_ST_TO_CENTRAL = trip("to_central", ("Main St", ["S1"]), ("Central", ["C1", "C2"]))


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_board_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a board's next three departures, LOC1 two minutes late.

    Central Station's board shows only the express route.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(
        TRIP_UPDATES_URL, content=trip_updates_message(("LOC1", "S1", 120))
    )
    entry = url_feed(
        MAIN_ST_BOARD,
        CENTRAL_EXPRESS_BOARD,
        **{CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL},
    )
    await setup_feed(hass, entry)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_headsign_shown_at_the_stop(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a departure's headsign is the one shown where it is boarded.

    LOC1 shows "Central & Depot" at Main St, though the trip's headsign is
    Depot; DEV1 shows the trip's.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(MAIN_ST_BOARD, MAIN_ST_TO_CENTRAL))
    for entity_id, trip_id, headsign in (
        ("sensor.main_st_next_departure", "DEV1", "Depot"),
        ("sensor.main_st_second_departure", "LOC1", "Central & Depot"),
        ("sensor.main_st_central_next_departure", "LOC1", "Central & Depot"),
    ):
        attributes = hass.states.get(entity_id).attributes
        assert attributes["trip_id"] == trip_id
        assert attributes["headsign"] == headsign


async def test_later_departures_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test only the next departure is enabled at first."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(MAIN_ST_BOARD))
    assert hass.states.get("sensor.main_st_next_departure").state == (
        "2026-12-07T14:00:00+00:00"
    )
    for key in ("second_departure", "third_departure"):
        entity_id = f"sensor.main_st_{key}"
        assert hass.states.get(entity_id) is None
        assert (
            entity_registry.async_get(entity_id).disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_board_without_realtime(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed without realtime shows the schedule."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(MAIN_ST_BOARD))
    state = hass.states.get("sensor.main_st_second_departure")
    assert state.state == "2026-12-07T14:05:00+00:00"
    assert state.attributes["trip_id"] == "LOC1"
    assert state.attributes["realtime"] is False
    assert state.attributes["predicted_departure"] is None


async def test_board_without_departures(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a stop that no fixed route serves has no next departure."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(stop_board("hospital", "Hospital East", ["H1"])))
    state = hass.states.get("sensor.hospital_east_next_departure")
    assert state.state == STATE_UNKNOWN
    assert "trip_id" not in state.attributes


async def test_departure_passes(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the board moves on as its first departure leaves.

    Without realtime the board is polled every 5 minutes, but also just after
    its first departure.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(MAIN_ST_BOARD))
    state = hass.states.get("sensor.main_st_next_departure")
    assert state.attributes["trip_id"] == "DEV1"

    freezer.tick(timedelta(minutes=2, seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.main_st_next_departure")
    assert state.state == "2026-12-07T14:05:00+00:00"
    assert state.attributes["trip_id"] == "LOC1"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_trip_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a trip's next three departures, LOC1 two minutes late.

    A boarding reaching both platforms is one row, its earliest arrival:
    LOC1 at platform 1.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(
        TRIP_UPDATES_URL, content=trip_updates_message(("LOC1", "S1", 120))
    )
    entry = url_feed(MAIN_ST_TO_CENTRAL, **{CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL})
    await setup_feed(hass, entry)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    state = hass.states.get("sensor.main_st_central_next_departure")
    assert state.state == "2026-12-07T14:07:00+00:00"
    assert state.attributes["trip_id"] == "LOC1"
    assert state.attributes["predicted_arrival"].isoformat() == (
        "2026-12-07T14:17:00+00:00"
    )
    state = hass.states.get("sensor.main_st_central_second_departure")
    assert state.state == "2026-12-07T15:05:00+00:00"
    assert state.attributes["trip_id"] == "LOC2"
    state = hass.states.get("sensor.main_st_central_third_departure")
    assert state.state == "2026-12-08T14:05:00+00:00"
    assert state.attributes["trip_id"] == "LOC1"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_trip_boardings(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test each boarding of a run is a row: LOC1 leaves from both platforms."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(
        hass, url_feed(trip("to_depot", ("Central", ["C1", "C2"]), ("Depot", ["S2"])))
    )
    rows = [
        hass.states.get(f"sensor.central_depot_{which}_departure")
        for which in ("next", "second", "third")
    ]
    assert [(row.state, row.attributes["trip_id"]) for row in rows] == [
        ("2026-12-07T14:10:00+00:00", "EXP1"),
        ("2026-12-07T14:15:00+00:00", "LOC1"),
        ("2026-12-07T14:17:00+00:00", "LOC1"),
    ]


async def _static_updated(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Tell the departures the schedule changed, as its coordinator does."""
    entry.runtime_data.realtime.async_static_updated()


async def _update_entity(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Ask for a board's sensor to be updated."""
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": "sensor.main_st_next_departure"},
        blocking=True,
    )


@pytest.mark.parametrize(
    "request_refresh",
    [_static_updated, _update_entity],
    ids=["schedule_updated", "update_entity"],
)
async def test_refresh_asked_during_a_long_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    request_refresh: Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]],
) -> None:
    """Test a refresh asked for while a poll runs past the cooldown comes after it.

    Polling is off, so nothing else would read again. The debouncer drops
    the request when its cooldown ends during the poll; the poll asks
    again as it ends, and nothing more is read after.
    """
    assert await async_setup_component(hass, "homeassistant", {})
    serve_schedule(aioclient_mock, STATIC_URL)
    entry = url_feed(MAIN_ST_BOARD)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    read = TransitFeedHandle.get_arrivals
    release = asyncio.Event()
    reads = 0

    async def get_arrivals(
        handle: TransitFeedHandle, queries: list[ArrivalsQuery], **kwargs: Any
    ) -> Any:
        nonlocal reads
        reads += 1
        if reads == 1:
            await release.wait()
        return await read(handle, queries, **kwargs)

    with patch.object(TransitFeedHandle, "get_arrivals", get_arrivals):
        poll = hass.async_create_task(
            entry.runtime_data.realtime.async_request_refresh()
        )
        for _ in range(50):
            await asyncio.sleep(0)
        await request_refresh(hass, entry)
        for _ in range(50):
            await asyncio.sleep(0)
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        for _ in range(50):
            await asyncio.sleep(0)
        release.set()
        await poll
        await hass.async_block_till_done(wait_background_tasks=True)
        assert reads == 1
        await _tick(hass, freezer)
        assert reads == 2
        for _ in range(3):
            await _tick(hass, freezer)
    assert reads == 2


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move time on by the refresh cooldown and run what was due."""
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
