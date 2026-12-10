"""Tests for the stations nearby boards keep, where their trackers are."""

from collections.abc import Generator
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from aiomobilitydatabase.feeds import great_circle_m
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.device_tracker import DeviceTrackerEntityStateAttribute
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.gtfs.const import CONF_MAX_STATIONS
from custom_components.mobility_data.gtfs.coordinator import (
    GtfsRealtimeCoordinator,
    NearbyRead,
)

from . import (
    CENTRAL,
    DEPOT,
    MAIN_ST,
    NOW,
    PLATFORM_2,
    STATIC_URL,
    gtfs_zip,
    nearby_board,
    serve_schedule,
    set_zone,
    setup_feed,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

# Main St to Central Station's nearer platform.
TO_PLATFORM_2 = great_circle_m(*MAIN_ST, *PLATFORM_2)


def _place(hass: HomeAssistant, entity_id: str, place: tuple[float, float]) -> None:
    """Set a tracker's state at a place, away from home."""
    hass.states.async_set(
        entity_id,
        STATE_NOT_HOME,
        {
            EntityStateAttribute.LATITUDE: place[0],
            EntityStateAttribute.LONGITUDE: place[1],
        },
    )


def _kept(read: NearbyRead) -> list[tuple[str, tuple[str, ...], int]]:
    """Return each kept station's id, stops and distance in whole meters."""
    return [
        (kept.station.id, kept.station.stop_ids, round(kept.distance_m))
        for kept in read.stations
    ]


def _read(entry: MockConfigEntry, subentry_id: str = "alex") -> NearbyRead:
    """Return the stations a board keeps now."""
    return entry.runtime_data.realtime.nearby[subentry_id]


@pytest.fixture
def requests() -> Generator[MagicMock]:
    """Count the refreshes the departures' coordinator is asked for."""
    with patch.object(
        GtfsRealtimeCoordinator, "async_request_refresh", autospec=True
    ) as request:
        yield request


async def _setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *boards: Any,
    schedule: bytes | None = None,
) -> MockConfigEntry:
    serve_schedule(aioclient_mock, STATIC_URL, schedule)
    entry = url_feed(*boards)
    await setup_feed(hass, entry)
    return entry


async def test_nearest_first(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the stations in the circle are kept nearest first, whole.

    Central Station's distance is its nearer platform's.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 1000, 5)
    )
    read = _read(entry)
    assert read.circle is not None
    assert (read.circle.latitude, read.circle.longitude) == MAIN_ST
    assert read.circle.radius_m == 1000
    assert _kept(read) == [
        ("S1", ("S1",), 0),
        ("CENTRAL", ("C1", "C2"), round(TO_PLATFORM_2)),
    ]
    assert read.stop_ids == ("S1", "C1", "C2")


async def test_cap(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test only as many of the nearest stations as the cap are kept."""
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 1000, 1)
    )
    assert _kept(_read(entry)) == [("S1", ("S1",), 0)]


async def test_ties_by_station_id(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test stations as far away are ranked by id, before the cap cuts them.

    An annex shares Main St's spot: its id comes first.
    """
    stops = (
        "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
        "S1,Main St,41.000,-87.000,,\n"
        "A1,Main St Annex,41.000,-87.000,,\n"
        "S2,Depot,41.020,-87.020,,\n"
    )
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass,
        aioclient_mock,
        nearby_board("alex", "person.alex", 1000, 2),
        nearby_board("alex_one", "person.alex", 1000, 1),
        schedule=gtfs_zip({"stops.txt": stops}),
    )
    assert _kept(_read(entry)) == [("A1", ("A1",), 0), ("S1", ("S1",), 0)]
    assert _kept(_read(entry, "alex_one")) == [("A1", ("A1",), 0)]


async def test_station_at_the_edge(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a station whose nearest stop is exactly at the radius is kept."""
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass,
        aioclient_mock,
        nearby_board("alex", "person.alex", TO_PLATFORM_2, 5),
        nearby_board("alex_inside", "person.alex", TO_PLATFORM_2 - 0.01, 4),
    )
    assert [kept.station.id for kept in _read(entry).stations] == ["S1", "CENTRAL"]
    assert _read(entry).stations[1].distance_m == TO_PLATFORM_2
    assert [kept.station.id for kept in _read(entry, "alex_inside").stations] == ["S1"]


@pytest.mark.usefixtures("no_stop_scan")
async def test_whole_station_kept(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a kept station brings its platforms outside the circle.

    Within 10 m of platform 2 only it is in the circle; platform 1, 28 m
    away, comes with its station.
    """
    _place(hass, "person.alex", PLATFORM_2)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 10, 5)
    )
    assert _kept(_read(entry)) == [("CENTRAL", ("C1", "C2"), 0)]
    assert _read(entry).stations[0].station.name == "Central Station"


async def test_no_station_in_range(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a position with no station in range keeps none."""
    _place(hass, "person.alex", (40.7, -74.0))
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    read = _read(entry)
    assert read.circle is not None
    assert read.stations == ()
    assert read.stop_ids == ()


async def test_placed_in_its_zone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a tracker without coordinates is placed at its first existing zone."""
    set_zone(hass, "zone.depot", DEPOT, 100)
    hass.states.async_set(
        "device_tracker.router",
        "Depot",
        {DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.gone", "zone.depot"]},
    )
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "device_tracker.router", 500, 5)
    )
    assert _kept(_read(entry)) == [("S2", ("S2",), 0)]


async def test_following_a_zone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a board following a zone keeps the stations near its center.

    The radius is the board's, not the zone's. The board moves with the
    zone, and has no position while the zone is gone.
    """
    set_zone(hass, "zone.depot", DEPOT, 10)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("depot", "zone.depot", 500, 5)
    )
    assert _kept(_read(entry, "depot")) == [("S2", ("S2",), 0)]

    set_zone(hass, "zone.depot", PLATFORM_2, 10)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [kept.station.id for kept in _read(entry, "depot").stations] == ["CENTRAL"]

    hass.states.async_remove("zone.depot")
    await hass.async_block_till_done(wait_background_tasks=True)
    read = _read(entry, "depot")
    assert read.circle is None
    assert read.stations == ()


async def test_legacy_scanner_at_home(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a legacy scanner at home, listing no zones, is placed at home."""
    set_zone(hass, "zone.home", CENTRAL, 100)
    hass.states.async_set("device_tracker.scanner", STATE_HOME)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "device_tracker.scanner", 1000, 5)
    )
    assert [kept.station.id for kept in _read(entry).stations] == ["CENTRAL", "S1"]


@pytest.mark.parametrize(
    ("state", "attributes"),
    [
        (STATE_NOT_HOME, {}),
        (STATE_UNKNOWN, {}),
        (
            STATE_UNAVAILABLE,
            {
                EntityStateAttribute.LATITUDE: MAIN_ST[0],
                EntityStateAttribute.LONGITUDE: MAIN_ST[1],
            },
        ),
        (None, {}),
        (
            STATE_NOT_HOME,
            {
                EntityStateAttribute.LATITUDE: float("nan"),
                EntityStateAttribute.LONGITUDE: MAIN_ST[1],
            },
        ),
        (
            STATE_NOT_HOME,
            {
                EntityStateAttribute.LATITUDE: MAIN_ST[0],
                EntityStateAttribute.LONGITUDE: float("inf"),
            },
        ),
    ],
    ids=["no_gps", "unknown", "unavailable", "gone", "nan", "infinite"],
)
async def test_no_position(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    state: str | None,
    attributes: dict[str, Any],
) -> None:
    """Test a tracker away without GPS, unknown, unavailable or gone has no position.

    Nor has one reporting a coordinate that isn't a finite number.
    """
    if state is not None:
        hass.states.async_set("person.alex", state, attributes)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    read = _read(entry)
    assert read.circle is None
    assert read.stations == ()


async def test_move_keeping_the_stations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move keeping the same stations updates their distances, no refresh."""
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 1000, 5)
    )
    requests.reset_mock()
    _place(hass, "person.alex", (41.001, -87.001))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [kept.station.id for kept in _read(entry).stations] == ["S1", "CENTRAL"]
    assert round(_read(entry).stations[0].distance_m) == round(
        great_circle_m(*MAIN_ST, 41.001, -87.001)
    )
    requests.assert_not_called()


async def test_move_changing_the_stations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move changing the stations kept asks for one refresh.

    Two boards changing at once still ask for one.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass,
        aioclient_mock,
        nearby_board("alex", "person.alex", 500, 5),
        nearby_board("alex_one", "person.alex", 1000, 1),
    )
    assert [kept.station.id for kept in _read(entry).stations] == ["S1"]
    requests.reset_mock()
    _place(hass, "person.alex", PLATFORM_2)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [kept.station.id for kept in _read(entry).stations] == ["CENTRAL"]
    assert [kept.station.id for kept in _read(entry, "alex_one").stations] == [
        "CENTRAL"
    ]
    requests.assert_called_once()


async def test_reorder_is_no_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test the same stations in another order ask for no refresh."""
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 1000, 5)
    )
    requests.reset_mock()
    _place(hass, "person.alex", (41.004, -87.004))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [kept.station.id for kept in _read(entry).stations] == ["CENTRAL", "S1"]
    requests.assert_not_called()


async def test_losing_and_finding_the_position(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test losing the position drops the stations without a refresh.

    Nothing is left to read: the board's rows are hidden. Another change
    without a position (its battery, say) asks for nothing either; finding
    the position asks for one.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 1000, 5)
    )
    requests.reset_mock()
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _read(entry).circle is None
    assert _read(entry).stations == ()
    requests.assert_not_called()

    requests.reset_mock()
    hass.states.async_set("person.alex", STATE_UNKNOWN, {"battery": 50})
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_not_called()

    _place(hass, "person.alex", MAIN_ST)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_read(entry).stations) == 2
    requests.assert_called_once()


async def test_following_its_zone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a tracker placed at its zone moves with the zone.

    A zone it isn't placed in changes nothing.
    """
    set_zone(hass, "zone.work", MAIN_ST, 100)
    hass.states.async_set(
        "device_tracker.router",
        "Work",
        {DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.work"]},
    )
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "device_tracker.router", 500, 5)
    )
    assert _kept(_read(entry)) == [("S1", ("S1",), 0)]
    requests.reset_mock()
    set_zone(hass, "zone.elsewhere", DEPOT, 100)
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_not_called()

    set_zone(hass, "zone.work", DEPOT, 100)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _kept(_read(entry)) == [("S2", ("S2",), 0)]
    requests.assert_called_once()


async def test_move_before_a_new_board_is_built(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    requests: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a move between adding a board and the reload building it.

    The new board is skipped (the reload keeps its stations); the board
    already there still keeps the stations near it now and asks for a poll.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    requests.reset_mock()
    with patch.object(hass.config_entries, "async_reload", autospec=True):
        hass.config_entries.async_add_subentry(
            entry, ConfigSubentry(**nearby_board("bo", "person.bo", 500, 5))
        )
        _place(hass, "person.alex", PLATFORM_2)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert "bo" not in entry.runtime_data.realtime.nearby
    assert [kept.station.id for kept in _read(entry).stations] == ["CENTRAL"]
    requests.assert_called_once()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_moving_out_of_range(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move to where no station is in range asks for no refresh.

    Moving back in range asks for one.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    requests.reset_mock()
    _place(hass, "person.alex", (40.7, -74.0))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _read(entry).circle is not None
    assert _read(entry).stations == ()
    requests.assert_not_called()

    _place(hass, "person.alex", MAIN_ST)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [kept.station.id for kept in _read(entry).stations] == ["S1"]
    requests.assert_called_once()


async def test_not_followed_once_unloaded(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a move after the entry unloads keeps nothing and raises nothing."""
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    coordinator = entry.runtime_data.realtime
    kept = coordinator.nearby["alex"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    _place(hass, "person.alex", PLATFORM_2)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.nearby["alex"] is kept
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_followed_once_after_reconfigure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a move after reconfiguring a board is followed by the new poller only.

    The reload starts another; the one before it keeps nothing.
    """
    _place(hass, "person.alex", MAIN_ST)
    entry = await _setup(
        hass, aioclient_mock, nearby_board("alex", "person.alex", 500, 5)
    )
    before = entry.runtime_data.realtime
    kept = before.nearby["alex"]
    hass.config_entries.async_update_subentry(
        entry,
        entry.subentries["alex"],
        data={**entry.subentries["alex"].data, CONF_MAX_STATIONS: 1},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    after = entry.runtime_data.realtime
    assert after is not before
    _place(hass, "person.alex", PLATFORM_2)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert before.nearby["alex"] is kept
    assert [kept.station.id for kept in after.nearby["alex"].stations] == ["CENTRAL"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
