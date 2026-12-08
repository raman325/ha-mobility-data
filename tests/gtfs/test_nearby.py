"""Tests for the entities of nearby boards."""

import asyncio
from collections.abc import Generator, Sequence
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from aiomobilitydatabase.feeds import ArrivalsQuery, TransitFeedHandle, great_circle_m
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import (
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.mobility_data.gtfs.coordinator import GtfsRealtimeCoordinator

from . import (
    HOSPITAL,
    MAIN_ST,
    NOW,
    PLATFORM_2,
    STATIC_URL,
    nearby_board,
    serve_schedule,
    setup_feed,
    url_feed,
)

pytestmark = [
    pytest.mark.freeze_time(NOW),
    pytest.mark.usefixtures("entity_registry_enabled_by_default"),
]

# The entities of a board following Alex within 1000 m, or 700 m.
ALEX = "sensor.alex_nearby_1000_m"
ALEX_700 = "sensor.alex_nearby_700_m"
DEPARTURES = ("next_departure", "second_departure", "third_departure")
ENTITIES = (*DEPARTURES, "nearest_station")


def _place(hass: HomeAssistant, place: tuple[float, float]) -> None:
    """Set Alex's state at a place, away from home."""
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: place[0],
            EntityStateAttribute.LONGITUDE: place[1],
        },
    )


async def _setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, radius: float = 1000
) -> MockConfigEntry:
    serve_schedule(aioclient_mock, STATIC_URL)
    entry = url_feed(nearby_board("alex", "person.alex", radius, 5))
    await setup_feed(hass, entry)
    return entry


@pytest.fixture
def requests() -> Generator[MagicMock]:
    """Count the refreshes the departures' coordinator is asked for, doing none."""
    with patch.object(
        GtfsRealtimeCoordinator, "async_request_refresh", autospec=True
    ) as request:
        yield request


async def test_nearby_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a board's departures at Main St and Central Station, and the nearest."""
    _place(hass, MAIN_ST)
    entry = await _setup(hass, aioclient_mock)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_rows_name_their_station(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test each departure names its station, and how far it is in whole meters."""
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock)
    central = round(great_circle_m(*MAIN_ST, *PLATFORM_2))
    for key, trip_id, station_id, station_name, distance in (
        ("next_departure", "DEV1", "S1", "Main St", 0),
        ("second_departure", "LOC1", "S1", "Main St", 0),
        ("third_departure", "EXP1", "CENTRAL", "Central Station", central),
    ):
        attributes = hass.states.get(f"{ALEX}_{key}").attributes
        assert attributes["trip_id"] == trip_id
        assert attributes["station_id"] == station_id
        assert attributes["station_name"] == station_name
        assert attributes["distance_m"] == distance
        assert isinstance(attributes["distance_m"], int)
    nearest = hass.states.get(f"{ALEX}_nearest_station")
    assert nearest.state == "Main St"
    assert nearest.attributes["station_id"] == "S1"
    assert nearest.attributes["distance_m"] == 0


async def test_no_position(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test every entity is unavailable while the tracker has no position."""
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await _setup(hass, aioclient_mock)
    for key in ENTITIES:
        assert hass.states.get(f"{ALEX}_{key}").state == STATE_UNAVAILABLE

    _place(hass, MAIN_ST)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(f"{ALEX}_next_departure").attributes["trip_id"] == "DEV1"
    assert hass.states.get(f"{ALEX}_nearest_station").state == "Main St"


async def test_no_station_in_range(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test everything is unknown with no station in range; the board is there."""
    _place(hass, (40.7, -74.0))
    await _setup(hass, aioclient_mock)
    for key in ENTITIES:
        state = hass.states.get(f"{ALEX}_{key}")
        assert state.state == STATE_UNKNOWN
        assert "station_id" not in state.attributes


async def test_stations_without_departures(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test departures are unknown at stations with none; the nearest shows.

    Only on-demand service calls at the hospital's stops, the east one a
    hair nearer.
    """
    _place(hass, HOSPITAL)
    await _setup(hass, aioclient_mock, radius=700)
    for key in DEPARTURES:
        assert hass.states.get(f"sensor.alex_nearby_700_m_{key}").state == (
            STATE_UNKNOWN
        )
    nearest = hass.states.get("sensor.alex_nearby_700_m_nearest_station")
    assert nearest.state == "Hospital East"


async def test_move_keeping_the_stations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move keeping the stations shows their new distances without a poll."""
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock)
    requests.reset_mock()
    moved = (41.001, -87.001)
    _place(hass, moved)
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_not_called()
    to_main_st = round(great_circle_m(*moved, *MAIN_ST))
    assert to_main_st > 0
    attributes = hass.states.get(f"{ALEX}_next_departure").attributes
    assert attributes["distance_m"] == to_main_st
    nearest = hass.states.get(f"{ALEX}_nearest_station")
    assert nearest.attributes["distance_m"] == to_main_st


async def test_dropped_station_hidden_until_the_poll(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a station a move drops shows no departures while its poll is due.

    Within 700 m of Main St, then of a spot by Central Station: Main St
    drops out, so only EXP1 (from Central Station) is left to show.
    """
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock, radius=700)
    assert (
        hass.states.get(f"{ALEX_700}_next_departure").attributes["station_id"] == "S1"
    )
    requests.reset_mock()
    _place(hass, (41.006, -87.006))
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_called_once()
    next_departure = hass.states.get(f"{ALEX_700}_next_departure")
    assert next_departure.attributes["trip_id"] == "EXP1"
    assert next_departure.attributes["station_id"] == "CENTRAL"
    assert hass.states.get(f"{ALEX_700}_second_departure").state == STATE_UNKNOWN
    assert hass.states.get(f"{ALEX_700}_nearest_station").state == "Central Station"


async def test_new_stations_shown_after_the_poll(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the poll a move asks for shows the new stations' departures."""
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock, radius=700)
    _place(hass, (41.006, -87.006))
    await hass.async_block_till_done(wait_background_tasks=True)
    for key, trip_id in (
        ("next_departure", "EXP1"),
        ("second_departure", "LOC1"),
        ("third_departure", "LOC1"),
    ):
        attributes = hass.states.get(f"{ALEX_700}_{key}").attributes
        assert attributes["trip_id"] == trip_id
        assert attributes["station_id"] == "CENTRAL"


async def test_losing_the_position(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test losing the position makes every entity unavailable without a poll."""
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock)
    requests.reset_mock()
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_not_called()
    for key in ENTITIES:
        assert hass.states.get(f"{ALEX}_{key}").state == STATE_UNAVAILABLE


async def test_moving_out_of_range(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move leaving no station in range shows everything unknown, no poll."""
    _place(hass, MAIN_ST)
    await _setup(hass, aioclient_mock)
    requests.reset_mock()
    _place(hass, (40.7, -74.0))
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_not_called()
    for key in ENTITIES:
        assert hass.states.get(f"{ALEX}_{key}").state == STATE_UNKNOWN


async def _let_run() -> None:
    """Let the tasks that can run go on, while a read is held."""
    for _ in range(50):
        await asyncio.sleep(0)


def _hold_first_read(asked: list[list[Sequence[str]]], release: asyncio.Event) -> Any:
    """Patch the arrivals reads to note their stops and hold the first."""
    read = TransitFeedHandle.get_arrivals

    async def get_arrivals(
        handle: TransitFeedHandle, queries: list[ArrivalsQuery], **kwargs: Any
    ) -> Any:
        asked.append([query.stop_ids for query in queries])
        if len(asked) == 1:
            await release.wait()
        return await read(handle, queries, **kwargs)

    return patch.object(TransitFeedHandle, "get_arrivals", get_arrivals)


@pytest.mark.parametrize("held", [3, 11])
async def test_move_during_a_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    held: int,
) -> None:
    """Test a move while a poll runs is read just after it, however long it runs.

    The poll reads Main St's and Central Station's stops; meanwhile Alex
    moves where only Central Station is in range. A refresh asked for
    while a poll runs past the refresh cooldown (10 s) would be dropped.
    """
    _place(hass, MAIN_ST)
    entry = await _setup(hass, aioclient_mock, radius=700)
    release = asyncio.Event()
    asked: list[list[Sequence[str]]] = []
    with _hold_first_read(asked, release):
        poll = hass.async_create_task(
            entry.runtime_data.realtime.async_request_refresh()
        )
        await _let_run()
        _place(hass, (41.006, -87.006))
        await _let_run()
        freezer.tick(timedelta(seconds=held))
        async_fire_time_changed(hass)
        await _let_run()
        release.set()
        await poll
        await hass.async_block_till_done()
        assert hass.states.get(f"{ALEX_700}_second_departure").state == (STATE_UNKNOWN)
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert asked[:2] == [[("S1", "C1", "C2")], [("C1", "C2")]]
    second = hass.states.get(f"{ALEX_700}_second_departure")
    assert second.attributes["trip_id"] == "LOC1"
    assert second.attributes["station_id"] == "CENTRAL"


@pytest.mark.parametrize(
    "state",
    [
        {
            "new_state": STATE_NOT_HOME,
            "attributes": {
                EntityStateAttribute.LATITUDE: 41.001,
                EntityStateAttribute.LONGITUDE: -87.001,
            },
        },
        {"new_state": STATE_UNKNOWN},
    ],
    ids=["same_stations", "no_position"],
)
async def test_move_during_a_poll_reading_nothing_new(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    state: dict[str, Any],
) -> None:
    """Test a move during a poll keeping the same stations, or none, polls no sooner."""
    _place(hass, MAIN_ST)
    entry = await _setup(hass, aioclient_mock, radius=700)
    release = asyncio.Event()
    asked: list[list[Sequence[str]]] = []
    with _hold_first_read(asked, release):
        poll = hass.async_create_task(
            entry.runtime_data.realtime.async_request_refresh()
        )
        await _let_run()
        hass.states.async_set("person.alex", **state)
        await _let_run()
        release.set()
        await poll
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(asked) == 1
