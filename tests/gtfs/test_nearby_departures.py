"""Tests for reading the departures of nearby boards in each poll."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from aiomobilitydatabase.feeds import ArrivalsQuery, TransitFeedHandle
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.const import STATE_NOT_HOME, STATE_UNKNOWN, EntityStateAttribute
from homeassistant.core import HomeAssistant

from . import (
    MAIN_ST,
    NOW,
    PLATFORM_2,
    STATIC_URL,
    nearby_board,
    serve_schedule,
    setup_feed,
    stop_board,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

# The fixture feed's time zone.
CHICAGO = ZoneInfo("America/Chicago")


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


@pytest.fixture
def get_arrivals() -> Generator[MagicMock]:
    """Watch the feed's arrivals reads."""
    with patch.object(
        TransitFeedHandle,
        "get_arrivals",
        autospec=True,
        side_effect=TransitFeedHandle.get_arrivals,
    ) as spy:
        yield spy


def _rows(entry: MockConfigEntry, subentry_id: str) -> list[tuple[str, str, str]]:
    """Return each departure of a board: its trip, stop and local time."""
    return [
        (
            row.trip_id,
            row.stop_id,
            f"{row.effective_departure.astimezone(CHICAGO):%H:%M}",
        )
        for row in entry.runtime_data.realtime.data.departures[subentry_id]
    ]


async def test_rows_of_several_stations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, get_arrivals: MagicMock
) -> None:
    """Test a board's rows merge its stations' departures, soonest first.

    Its query has the stations' stops, unfiltered, in the poll's one
    arrivals read beside the stop boards'.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, "person.alex", MAIN_ST)
    entry = url_feed(
        stop_board("depot", "Depot", ["S2"], route_ids=["EXP"]),
        nearby_board("alex", "person.alex", 1000, 5),
    )
    await setup_feed(hass, entry)
    assert _rows(entry, "alex") == [
        ("DEV1", "S1", "08:00"),
        ("LOC1", "S1", "08:05"),
        ("EXP1", "C1", "08:10"),
    ]
    get_arrivals.assert_called_once()
    assert get_arrivals.call_args.args[1] == [
        ArrivalsQuery(stop_ids=["S2"], route_ids=["EXP"], headsigns=None, limit=3),
        ArrivalsQuery(
            stop_ids=["S1", "C1", "C2"], route_ids=None, headsigns=None, limit=3
        ),
    ]


async def test_platforms_outside_the_circle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a kept station's platform outside the circle shows its departures.

    Within 10 m of platform 2, EXP1 leaves from platform 1.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, "person.alex", PLATFORM_2)
    entry = url_feed(nearby_board("alex", "person.alex", 10, 5))
    await setup_feed(hass, entry)
    assert _rows(entry, "alex") == [
        ("EXP1", "C1", "08:10"),
        ("LOC1", "C1", "08:15"),
        ("LOC1", "C2", "08:17"),
    ]


@pytest.mark.parametrize(
    "place", [None, (40.7, -74.0)], ids=["no_position", "no_station"]
)
async def test_nothing_to_read(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    get_arrivals: MagicMock,
    place: tuple[float, float] | None,
) -> None:
    """Test a board without a position, or a station in range, reads nothing."""
    serve_schedule(aioclient_mock, STATIC_URL)
    if place is None:
        hass.states.async_set("person.alex", STATE_UNKNOWN)
    else:
        _place(hass, "person.alex", place)
    entry = url_feed(
        stop_board("main_st", "Main St", ["S1"]),
        nearby_board("alex", "person.alex", 500, 5),
    )
    await setup_feed(hass, entry)
    assert _rows(entry, "alex") == []
    get_arrivals.assert_called_once()
    assert [query.stop_ids for query in get_arrivals.call_args.args[1]] == [("S1",)]


async def test_only_a_board_with_nothing_to_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, get_arrivals: MagicMock
) -> None:
    """Test a feed whose only board has no station in range reads no arrivals."""
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, "person.alex", (40.7, -74.0))
    entry = url_feed(nearby_board("alex", "person.alex", 500, 5))
    await setup_feed(hass, entry)
    assert _rows(entry, "alex") == []
    get_arrivals.assert_not_called()


async def test_new_stations_read_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a move to other stations reads their departures."""
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, "person.alex", MAIN_ST)
    entry = url_feed(nearby_board("alex", "person.alex", 10, 5))
    await setup_feed(hass, entry)
    assert [stop for _, stop, _ in _rows(entry, "alex")] == ["S1", "S1", "S1"]
    _place(hass, "person.alex", PLATFORM_2)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [stop for _, stop, _ in _rows(entry, "alex")] == ["C1", "C1", "C2"]
