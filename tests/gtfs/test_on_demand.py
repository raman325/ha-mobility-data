"""Tests for the entities of on-demand service."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import PickupDropOffType, TransitFeedHandle
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    get_fixture_path,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    STATE_NOT_HOME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gtfs.const import CONF_ROUTE_IDS
from custom_components.mobility_data.gtfs.coordinator import GtfsRealtimeCoordinator

from . import (
    HOSPITAL,
    MAIN_ST,
    NOW,
    STATIC_URL,
    gtfs_zip,
    on_demand,
    only_platform,
    serve_schedule,
    setup_feed,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

# The on-demand service around Main St: the deviated route DEV1 between 08:05
# and 08:25, booked by phone until 08:25, then Dial-a-Ride (drop-off only)
# from 09:00 to 17:00, booked by the day before. Only the deviated route
# picks up there.
DOWNTOWN = on_demand(
    "downtown",
    "Downtown",
    {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1], CONF_RADIUS: 1000},
    "41.00000,-87.00000,1000",
)
# Service that followed a zone, gone when zone circles became map circles.
UNPLACED = on_demand("gone", "Gone", {CONF_ZONE: "zone.gone"}, "zone.gone")
ALEX = on_demand(
    "alex",
    "alex (500 m)",
    {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500},
    "person.alex,500",
)


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move time on and run what was due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("platform", [Platform.BINARY_SENSOR, Platform.SENSOR])
async def test_on_demand_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
    platform: Platform,
) -> None:
    """Test whether service is available now, and the next window."""
    serve_schedule(aioclient_mock, STATIC_URL)
    entry = url_feed(DOWNTOWN)
    with only_platform(platform):
        await setup_feed(hass, entry)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_windows_open_and_close(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test service turns available as a window opens, and moves on as it closes."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(DOWNTOWN))
    assert hass.states.get("binary_sensor.downtown_available_now").state == STATE_OFF
    next_window = hass.states.get("sensor.downtown_next_window")
    assert next_window.state == "2026-12-07T14:05:00+00:00"
    assert next_window.attributes["route_id"] == "DEV"

    await _tick(hass, freezer, timedelta(minutes=7, seconds=2))
    assert hass.states.get("binary_sensor.downtown_available_now").state == STATE_ON
    next_window = hass.states.get("sensor.downtown_next_window")
    assert next_window.state == "2026-12-07T14:05:00+00:00"

    # Dial-a-Ride only drops off downtown from 09:00: the next pickup is the
    # deviated route's, the next weekday.
    await _tick(hass, freezer, timedelta(minutes=20))
    assert hass.states.get("binary_sensor.downtown_available_now").state == STATE_OFF
    next_window = hass.states.get("sensor.downtown_next_window")
    assert next_window.state == "2026-12-08T14:05:00+00:00"
    assert next_window.attributes["route_id"] == "DEV"


# Three Dial-a-Ride trips dropping off in town, but not picking up, from
# 07:50 to 08:00: open now, and sorting before the deviated route's window.
DROP_OFF_FIRST = {
    "trips.txt": get_fixture_path("gtfs/flex/trips.txt", DOMAIN).read_text()
    + "".join(f"ZONE,WEEKDAYS,DROP{n},,\n" for n in range(3)),
    "stop_times.txt": get_fixture_path("gtfs/flex/stop_times.txt", DOMAIN).read_text()
    + "".join(
        f"DROP{n},,,,,HOSPITAL,07:50:00,08:00:00,1,2,1,,,\n"
        f"DROP{n},,,,TOWN,,07:50:00,08:00:00,2,1,2,,,\n"
        for n in range(3)
    ),
}


async def test_drop_off_only_windows_are_left_out(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test windows a rider can't be picked up in don't count, before the limit.

    Downtown, three drop-off-only windows are open now and sort first: the
    service isn't available now, its next window is the deviated route's
    pickup, which a limit of three windows still reaches, and the next
    poll is at the interval, not when the drop-off windows close.
    """
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip(DROP_OFF_FIRST))
    entry = url_feed(DOWNTOWN)
    await setup_feed(hass, entry)
    assert hass.states.get("binary_sensor.downtown_available_now").state == STATE_OFF
    next_window = hass.states.get("sensor.downtown_next_window")
    assert next_window.state == "2026-12-07T14:05:00+00:00"
    assert next_window.attributes["route_id"] == "DEV"
    realtime = entry.runtime_data.realtime
    windows = realtime.data.on_demand["downtown"].windows
    assert windows
    assert all(
        window.service.pickup_type is not PickupDropOffType.NONE for window in windows
    )
    assert realtime.update_interval == timedelta(minutes=5)


async def test_booking_message_of_each_side(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test each side's booking message is the one for riders booking it.

    The rule's message is for riders booking both an on-demand pickup and
    drop-off, as on the deviated route; its pickup or drop-off message for
    those booking only that side, as on Dial-a-Ride, else its message.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    # Dial-a-Ride picks up at the hospital, from 09:00 like its drop-offs.
    hospital = on_demand(
        "hospital",
        "Hospital",
        {CONF_LATITUDE: HOSPITAL[0], CONF_LONGITUDE: HOSPITAL[1], CONF_RADIUS: 600},
        "41.01000,-87.03500,600",
    )
    hospital["data"] = {**hospital["data"], CONF_ROUTE_IDS: ["ZONE"]}
    await setup_feed(hass, url_feed(DOWNTOWN, hospital))
    deviated = hass.states.get("sensor.downtown_next_window").attributes
    assert deviated["route_id"] == "DEV"
    assert deviated["pickup_message"] == "Call when ready"
    assert deviated["drop_off_message"] == "Call when ready"
    pickup_only = hass.states.get("sensor.hospital_next_window").attributes
    assert pickup_only["route_id"] == "ZONE"
    assert pickup_only["pickup_message"] == (
        "Book your pickup by 5PM the business day before"
    )
    assert "drop_off_message" not in pickup_only


async def test_booking_message_falls_back(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a side booked alone without its own message shows the rule's.

    Here Dial-a-Ride also picks up downtown, unbooked, and its drop-offs
    there are booked by a rule with no drop-off message.
    """
    stop_times = (
        get_fixture_path("gtfs/flex/stop_times.txt", DOMAIN)
        .read_text()
        .replace(
            "ZONE1,,,,TOWN,,09:00:00,17:00:00,2,1,2,,DAY_BEFORE,",
            "ZONE1,,,,TOWN,,09:00:00,17:00:00,2,2,2,,DAY_BEFORE,",
        )
    )
    serve_schedule(aioclient_mock, STATIC_URL, gtfs_zip({"stop_times.txt": stop_times}))
    await setup_feed(hass, url_feed(DOWNTOWN))
    await _tick(hass, freezer, timedelta(minutes=28))
    drop_off_booked = hass.states.get("sensor.downtown_next_window").attributes
    assert drop_off_booked["route_id"] == "ZONE"
    assert drop_off_booked["drop_off_message"] == (
        "Book by 5PM the business day before"
    )
    assert "pickup_message" not in drop_off_booked


async def test_unplaced_service_is_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service whose zone was gone at migration is unavailable."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(UNPLACED))
    assert hass.states.get("sensor.gone_next_window").state == STATE_UNAVAILABLE
    assert (
        hass.states.get("binary_sensor.gone_available_now").state == STATE_UNAVAILABLE
    )


async def test_tracker_moving_away_and_gone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test service follows its tracker away, unavailable once it's gone.

    Moves are read at most every 10 seconds.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place_alex(hass, MAIN_ST)
    await setup_feed(hass, url_feed(ALEX))
    next_window = "sensor.alex_500_m_next_window"
    available_now = "binary_sensor.alex_500_m_available_now"
    assert hass.states.get(next_window).state == "2026-12-07T14:05:00+00:00"

    _place_alex(hass, (40.7, -74.0))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(next_window).state == STATE_UNKNOWN
    assert hass.states.get(available_now).state == STATE_OFF

    hass.states.async_remove("person.alex")
    await _tick(hass, freezer, timedelta(seconds=10))
    assert hass.states.get(next_window).state == STATE_UNAVAILABLE
    assert hass.states.get(available_now).state == STATE_UNAVAILABLE


async def test_following_a_tracker(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service follows a tracker, unavailable while it has no position."""
    serve_schedule(aioclient_mock, STATIC_URL)
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await setup_feed(hass, url_feed(ALEX))
    assert hass.states.get("sensor.alex_500_m_next_window").state == (STATE_UNAVAILABLE)

    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: MAIN_ST[0],
            EntityStateAttribute.LONGITUDE: MAIN_ST[1],
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.alex_500_m_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )


async def _let_run() -> None:
    """Let the tasks that can run go on, while a read is held."""
    for _ in range(50):
        await asyncio.sleep(0)


def _place_alex(hass: HomeAssistant, place: tuple[float, float]) -> None:
    """Set Alex's state at a place, away from home."""
    hass.states.async_set(
        "person.alex",
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: place[0],
            EntityStateAttribute.LONGITUDE: place[1],
        },
    )


@pytest.mark.parametrize(
    ("service", "move", "next_window"),
    [
        (
            ALEX,
            lambda hass, place: _place_alex(hass, place),
            "sensor.alex_500_m_next_window",
        ),
    ],
    ids=["tracker"],
)
async def test_move_during_a_long_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    service: Any,
    move: Callable[[HomeAssistant, tuple[float, float]], None],
    next_window: str,
) -> None:
    """Test a move while a poll runs past the cooldown is read within the next.

    The circle moves from far away to Main St while the poll reads the old
    one; the poll asks for another as it ends. Nothing more is read after.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    move(hass, (40.7, -74.0))
    entry = url_feed(service)
    await setup_feed(hass, entry)
    assert hass.states.get(next_window).state == STATE_UNKNOWN
    read = TransitFeedHandle.get_on_demand_windows
    release = asyncio.Event()
    circles: list[Circle] = []

    async def get_on_demand_windows(
        handle: TransitFeedHandle, circle: Circle, **kwargs: Any
    ) -> Any:
        circles.append(circle)
        if len(circles) == 1:
            await release.wait()
        return await read(handle, circle, **kwargs)

    with patch.object(
        TransitFeedHandle, "get_on_demand_windows", get_on_demand_windows
    ):
        poll = hass.async_create_task(
            entry.runtime_data.realtime.async_request_refresh()
        )
        await _let_run()
        move(hass, MAIN_ST)
        await _let_run()
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        await _let_run()
        release.set()
        await poll
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(next_window).state == STATE_UNKNOWN
        await _tick(hass, freezer, timedelta(seconds=10))
        assert hass.states.get(next_window).state == "2026-12-07T14:05:00+00:00"
        for _ in range(3):
            await _tick(hass, freezer, timedelta(seconds=10))
    assert [(circle.latitude, circle.longitude) for circle in circles] == [
        (40.7, -74.0),
        MAIN_ST,
    ]


async def test_move_during_the_first_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker moving during the first poll is read within the cooldown.

    It isn't followed until the first poll ends; polling is off.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place_alex(hass, (40.7, -74.0))
    entry = url_feed(ALEX)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    read = TransitFeedHandle.get_on_demand_windows
    release = asyncio.Event()
    circles: list[Circle] = []

    async def get_on_demand_windows(
        handle: TransitFeedHandle, circle: Circle, **kwargs: Any
    ) -> Any:
        circles.append(circle)
        if len(circles) == 1:
            await release.wait()
        return await read(handle, circle, **kwargs)

    with patch.object(
        TransitFeedHandle, "get_on_demand_windows", get_on_demand_windows
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        while not circles:
            await _let_run()
        _place_alex(hass, MAIN_ST)
        await _let_run()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        for _ in range(4):
            await _tick(hass, freezer, timedelta(seconds=10))
    assert [(circle.latitude, circle.longitude) for circle in circles] == [
        (40.7, -74.0),
        MAIN_ST,
    ]
    assert hass.states.get("sensor.alex_500_m_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )


@pytest.mark.parametrize(
    "place",
    [(float("nan"), MAIN_ST[1]), (MAIN_ST[0], float("inf"))],
    ids=["nan", "infinite"],
)
async def test_tracker_without_a_finite_position(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    place: tuple[float, float],
) -> None:
    """Test a tracker reporting a coordinate that isn't finite has no position.

    The service is unavailable, the poll works, and it is read no more
    often than the interval.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place_alex(hass, place)
    entry = url_feed(ALEX)
    await setup_feed(hass, entry)
    coordinator = entry.runtime_data.realtime
    assert coordinator.last_update_success
    assert hass.states.get("sensor.alex_500_m_next_window").state == (STATE_UNAVAILABLE)
    with patch.object(
        GtfsRealtimeCoordinator,
        "_async_poll",
        autospec=True,
        side_effect=GtfsRealtimeCoordinator._async_poll,
    ) as polls:
        await coordinator.async_request_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        for _ in range(12):
            await _tick(hass, freezer, timedelta(seconds=10))
    assert polls.call_count == 1
    assert coordinator.last_update_success


async def test_moving_during_every_long_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker moving during every long poll is read each cooldown.

    Each poll takes 11 s, past the refresh cooldown, so the move's own
    refresh is lost; the poll ends stale and asks for another, 10 s after
    it. Polling is off, so nothing else reads.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place_alex(hass, MAIN_ST)
    entry = url_feed(ALEX)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    read = TransitFeedHandle.get_on_demand_windows
    spots = [MAIN_ST, HOSPITAL]
    reads: list[datetime] = []

    async def get_on_demand_windows(
        handle: TransitFeedHandle, circle: Circle, **kwargs: Any
    ) -> Any:
        reads.append(dt_util.utcnow())
        _place_alex(hass, spots[len(reads) % 2])
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        return await read(handle, circle, **kwargs)

    with patch.object(
        TransitFeedHandle, "get_on_demand_windows", get_on_demand_windows
    ):
        await entry.runtime_data.realtime.async_refresh()
        for _ in range(40):
            await _tick(hass, freezer, timedelta(seconds=1))
    assert [read - reads[0] for read in reads] == [
        timedelta(seconds=seconds) for seconds in (0, 21, 42, 63, 84)
    ]
