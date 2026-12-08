"""Tests for the entities of nearby boards."""

import asyncio
from collections.abc import Generator, Sequence
from datetime import datetime, timedelta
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
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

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


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move time on and run what was due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _setup_without_polling(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, radius: float
) -> MockConfigEntry:
    """Set up a board with the entry's polling turned off."""
    serve_schedule(aioclient_mock, STATIC_URL)
    entry = url_feed(nearby_board("alex", "person.alex", radius, 5))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


@pytest.mark.parametrize("held", [3, 11])
@pytest.mark.parametrize(
    ("polling", "start"),
    [
        (True, "requested"),
        (True, "refreshed"),
        (True, "interval"),
        (False, "requested"),
        (False, "refreshed"),
    ],
    ids=[
        "polling-requested",
        "polling-refreshed",
        "polling-interval",
        "no_polling-requested",
        "no_polling-refreshed",
    ],
)
async def test_move_during_a_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    held: int,
    polling: bool,
    start: str,
) -> None:
    """Test a move while a poll runs is read within the cooldown after it.

    The poll reads Main St's and Central Station's stops; meanwhile Alex
    moves where only Central Station is in range. The move's own refresh
    is lost when the poll outlasts the refresh cooldown (10 s); the poll
    asks for another as it ends, which the cooldown holds back, whether
    it's held 3 s or 11 s. That holds for a poll requested, one
    refreshed outright (as at setup) and one on the interval, and with the
    entry's polling turned off. Nothing more is read after.
    """
    _place(hass, MAIN_ST)
    entry = (
        await _setup(hass, aioclient_mock, radius=700)
        if polling
        else await _setup_without_polling(hass, aioclient_mock, 700)
    )
    coordinator = entry.runtime_data.realtime
    release = asyncio.Event()
    asked: list[list[Sequence[str]]] = []
    with _hold_first_read(asked, release):
        if start == "interval":
            assert coordinator.update_interval is not None
            freezer.tick(coordinator.update_interval)
            async_fire_time_changed(hass)
        elif start == "requested":
            hass.async_create_task(coordinator.async_request_refresh())
        else:
            hass.async_create_task(coordinator.async_refresh())
        while not asked:
            await _let_run()
        _place(hass, (41.006, -87.006))
        await _let_run()
        freezer.tick(timedelta(seconds=held))
        async_fire_time_changed(hass)
        await _let_run()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(asked) == 1
        assert coordinator.data.nearby_station_ids["alex"] == {"S1", "CENTRAL"}
        await _tick(hass, freezer, 10)
        assert asked == [[("S1", "C1", "C2")], [("C1", "C2")]]
        assert coordinator.data.nearby_station_ids["alex"] == {"CENTRAL"}
        second = hass.states.get(f"{ALEX_700}_second_departure")
        assert second.attributes["trip_id"] == "LOC1"
        assert second.attributes["station_id"] == "CENTRAL"
        for _ in range(3):
            await _tick(hass, freezer, 10)
    assert asked == [[("S1", "C1", "C2")], [("C1", "C2")]]


@pytest.mark.parametrize("polling", [True, False], ids=["polling", "no_polling"])
async def test_move_during_the_first_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    polling: bool,
) -> None:
    """Test a move during the first poll is read within the cooldown after it.

    The tracker is followed before the first poll, so the move is a refresh
    asked for while it runs; the poll asks again as it ends.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 700, 5))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=not polling)
    release = asyncio.Event()
    asked: list[list[Sequence[str]]] = []
    with _hold_first_read(asked, release):
        assert await hass.config_entries.async_setup(entry.entry_id)
        while not asked:
            await _let_run()
        _place(hass, (41.006, -87.006))
        await _let_run()
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        await _let_run()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(asked) == 1
        assert hass.states.get(f"{ALEX_700}_nearest_station").state == (
            "Central Station"
        )
        await _tick(hass, freezer, 10)
        assert asked == [[("S1", "C1", "C2")], [("C1", "C2")]]
        for _ in range(3):
            await _tick(hass, freezer, 10)
    assert asked == [[("S1", "C1", "C2")], [("C1", "C2")]]
    assert hass.states.get(f"{ALEX_700}_second_departure").attributes["station_id"] == (
        "CENTRAL"
    )


@pytest.mark.parametrize("polling", [True, False], ids=["polling", "no_polling"])
async def test_move_just_after_the_first_end_check(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    polling: bool,
) -> None:
    """Test a move just after the first poll's end check is read after it.

    The poll has checked whether it's stale but not yet returned; the
    tracker is already followed, so the move asks for a refresh, which
    comes once the cooldown ends.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 700, 5))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=not polling)
    check = GtfsRealtimeCoordinator._async_read_again_if_stale
    checks = 0

    def check_then_move(coordinator: GtfsRealtimeCoordinator, *args: Any) -> None:
        nonlocal checks
        checks += 1
        check(coordinator, *args)
        if checks == 1:
            _place(hass, (41.006, -87.006))

    asked: list[list[Sequence[str]]] = []
    read = TransitFeedHandle.get_arrivals

    async def get_arrivals(
        handle: TransitFeedHandle, queries: list[ArrivalsQuery], **kwargs: Any
    ) -> Any:
        asked.append([query.stop_ids for query in queries])
        return await read(handle, queries, **kwargs)

    with (
        patch.object(TransitFeedHandle, "get_arrivals", get_arrivals),
        patch.object(
            GtfsRealtimeCoordinator, "_async_read_again_if_stale", check_then_move
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert asked == [[("S1", "C1", "C2")]]
        for _ in range(4):
            await _tick(hass, freezer, 10)
    assert asked == [[("S1", "C1", "C2")], [("C1", "C2")]]
    assert hass.states.get(f"{ALEX_700}_nearest_station").state == "Central Station"


async def test_moves_after_a_refused_key_ask_for_no_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker moving after the key was refused doesn't send it again.

    Reauthentication reloads the entry; until then, as Home Assistant stops
    polling, a move asks for no poll.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 700, 5))
    entry.add_to_hass(hass)
    polls = 0

    async def refused(coordinator: GtfsRealtimeCoordinator) -> Any:
        nonlocal polls
        polls += 1
        raise ConfigEntryAuthFailed("key refused")

    with patch.object(GtfsRealtimeCoordinator, "_async_update_data", refused):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert polls == 1
        for spot in (HOSPITAL, (41.006, -87.006), MAIN_ST):
            _place(hass, spot)
            await _tick(hass, freezer, 11)
        await _tick(hass, freezer, 60)
    assert polls == 1


async def test_moves_after_a_poll_that_works_again_ask_for_one(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a move asks for a poll again once a poll after the refusal worked."""
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 700, 5))
    entry.add_to_hass(hass)
    polls = 0
    poll = GtfsRealtimeCoordinator._async_update_data

    async def refused_once(coordinator: GtfsRealtimeCoordinator) -> Any:
        nonlocal polls
        polls += 1
        if polls == 1:
            raise ConfigEntryAuthFailed("key refused")
        return await poll(coordinator)

    with patch.object(GtfsRealtimeCoordinator, "_async_update_data", refused_once):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await entry.runtime_data.realtime.async_refresh()
        await _tick(hass, freezer, 11)
        assert polls == 2
        _place(hass, (41.006, -87.006))
        await _tick(hass, freezer, 11)
    assert polls == 3
    assert hass.states.get(f"{ALEX_700}_nearest_station").state == "Central Station"


async def test_refused_poll_asks_for_no_other(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll the key is refused for asks for no other as it ends.

    Alex changes stations while it runs, which would otherwise have the
    poll ask again; the refused key isn't sent again until reauthentication.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 700, 5))
    entry.add_to_hass(hass)
    release = asyncio.Event()
    asked: list[list[Sequence[str]]] = []
    with (
        _hold_first_read(asked, release),
        patch.object(
            GtfsRealtimeCoordinator,
            "_async_refusals",
            lambda coordinator: ConfigEntryAuthFailed("key refused"),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        while not asked:
            await _let_run()
        _place(hass, (41.006, -87.006))
        await _let_run()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        for _ in range(6):
            await _tick(hass, freezer, 10)
    assert asked == [[("S1", "C1", "C2")]]


async def test_moving_during_every_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker changing stations during every long poll is read each cooldown.

    Each poll takes 11 s, past the refresh cooldown, so the move's own
    refresh is lost; the poll ends stale and asks for another, 10 s after
    it. Polling is off, so nothing else reads.
    """
    _place(hass, MAIN_ST)
    entry = await _setup_without_polling(hass, aioclient_mock, 700)
    read = TransitFeedHandle.get_arrivals
    spots = [MAIN_ST, (41.006, -87.006)]
    reads: list[datetime] = []

    async def get_arrivals(
        handle: TransitFeedHandle, queries: list[ArrivalsQuery], **kwargs: Any
    ) -> Any:
        reads.append(dt_util.utcnow())
        _place(hass, spots[len(reads) % 2])
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        return await read(handle, queries, **kwargs)

    with patch.object(TransitFeedHandle, "get_arrivals", get_arrivals):
        await entry.runtime_data.realtime.async_refresh()
        for _ in range(40):
            await _tick(hass, freezer, 1)
    assert [read - reads[0] for read in reads] == [
        timedelta(seconds=seconds) for seconds in (0, 21, 42, 63, 84)
    ]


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
    """Test a move during a poll keeping the same stations, or none, reads nothing."""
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
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        await _let_run()
        release.set()
        await poll
        for _ in range(4):
            await _tick(hass, freezer, 10)
    assert asked == [[("S1", "C1", "C2")]]
