"""Tests for the service alerts of nearby boards."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from aiomobilitydatabase.feeds import AlertsQuery, TransitFeedHandle
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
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
    ALERTS_URL,
    MAIN_ST,
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    Alert,
    nearby_board,
    serve_schedule,
    service_alerts_message,
    setup_feed,
    trip_updates_message,
    url_feed,
)
from .test_alerts import ALERTS, REALTIME, serve_alerts

pytestmark = pytest.mark.freeze_time(NOW)

ALEX = nearby_board("alex", "person.alex", 1000, 5)
SERVICE_ALERTS = "sensor.alex_nearby_1000_m_service_alerts"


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


@pytest.fixture
def get_board_alerts() -> Generator[MagicMock]:
    """Watch the feed's alerts reads: all the boards' in one call, never one by one."""
    with (
        patch.object(
            TransitFeedHandle,
            "get_board_alerts",
            autospec=True,
            side_effect=TransitFeedHandle.get_board_alerts,
        ) as spy,
        patch.object(
            TransitFeedHandle,
            "get_alerts",
            side_effect=AssertionError("a board's alerts read on their own"),
        ),
    ):
        yield spy


@pytest.fixture
def requests() -> Generator[MagicMock]:
    """Count the refreshes the departures' coordinator is asked for, doing none."""
    with patch.object(
        GtfsRealtimeCoordinator, "async_request_refresh", autospec=True
    ) as request:
        yield request


async def _setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> MockConfigEntry:
    serve_alerts(aioclient_mock)
    entry = url_feed(ALEX, **REALTIME)
    await setup_feed(hass, entry)
    return entry


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_nearby_alert_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a board's alerts, and each of its departures', near Main St."""
    _place(hass, MAIN_ST)
    entry = await _setup(hass, aioclient_mock)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_alerts_that_apply(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    get_board_alerts: MagicMock,
) -> None:
    """Test a board counts its rows' alerts and those scoped to its stations.

    Read for every stop of the stations kept, with no route filter (None):
    the elevator alert names Central Station, whose platform 1 has no stop
    inside the circle; matched as objects, each counted once. The depot's,
    a station out of range, is left out, though active.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(
        ALERTS_URL,
        content=service_alerts_message(
            *ALERTS, Alert(id="depot", header="Depot closed", stop_id="S2")
        ),
    )
    _place(hass, MAIN_ST)
    await setup_feed(hass, url_feed(ALEX, **REALTIME))
    assert hass.states.get("sensor.flex_transit_active_alerts").state == "5"
    state = hass.states.get(SERVICE_ALERTS)
    headers = [alert["header"] for alert in state.attributes["alerts"]]
    assert sorted(headers) == [
        "Central Station elevator out",
        "Express detour",
        "LOC1 delayed",
        "Main St stop closed",
    ]
    assert state.state == "4"
    # The feed's alerts, and the board's, in one call.
    [read] = get_board_alerts.call_args_list
    assert read.args[1] == [
        AlertsQuery(),
        AlertsQuery(stop_ids=("S1", "C1", "C2"), route_ids=None),
    ]


async def test_no_station_in_range(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    get_board_alerts: MagicMock,
) -> None:
    """Test the board's alerts are unknown with no station in range, unread."""
    _place(hass, (40.7, -74.0))
    await _setup(hass, aioclient_mock)
    state = hass.states.get(SERVICE_ALERTS)
    assert state.state == STATE_UNKNOWN
    assert "alerts" not in state.attributes
    # Only the feed's alerts.
    [read] = get_board_alerts.call_args_list
    assert read.args[1] == [AlertsQuery()]


async def test_no_position(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the board's alerts are unavailable while the tracker has no position."""
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await _setup(hass, aioclient_mock)
    assert hass.states.get(SERVICE_ALERTS).state == STATE_UNAVAILABLE


async def test_no_alerts_source(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed without a service alerts source has no board alerts sensor."""
    serve_schedule(aioclient_mock, STATIC_URL)
    _place(hass, MAIN_ST)
    await setup_feed(hass, url_feed(ALEX))
    assert hass.states.get("sensor.alex_nearby_1000_m_next_departure") is not None
    assert hass.states.get(SERVICE_ALERTS) is None


async def test_unknown_until_a_dropped_station_is_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move dropping a station shows the alerts unknown until its poll.

    The alerts read are Main St's and Central Station's; past Central
    Station only it is in range.
    """
    _place(hass, MAIN_ST)
    entry = await _setup(hass, aioclient_mock)
    assert hass.states.get(SERVICE_ALERTS).state == "4"
    _place(hass, (41.01, -87.01))
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_called_once()
    state = hass.states.get(SERVICE_ALERTS)
    assert state.state == STATE_UNKNOWN
    assert "alerts" not in state.attributes

    await entry.runtime_data.realtime.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(SERVICE_ALERTS)
    assert "Main St stop closed" not in [
        alert["header"] for alert in state.attributes["alerts"]
    ]
    assert state.state == "3"


async def test_unknown_until_new_stations_are_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, requests: MagicMock
) -> None:
    """Test a move in range of stations shows the alerts unknown until their poll.

    Not 0: none were read for them.
    """
    _place(hass, (40.7, -74.0))
    await _setup(hass, aioclient_mock)
    _place(hass, MAIN_ST)
    await hass.async_block_till_done(wait_background_tasks=True)
    requests.assert_called_once()
    assert hass.states.get(SERVICE_ALERTS).state == STATE_UNKNOWN
