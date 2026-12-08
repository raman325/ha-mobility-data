"""Tests for the vehicles of departures."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.mobility_data.gtfs.const import (
    CONF_TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL,
)

from . import (
    NOW,
    STATIC_URL,
    TRIP_UPDATES_URL,
    VEHICLE_POSITIONS_URL,
    only_platform,
    serve_schedule,
    setup_feed,
    stop_board,
    trip,
    trip_updates_message,
    url_feed,
    vehicle_positions_message,
)

pytestmark = pytest.mark.freeze_time(NOW)

REALTIME = {
    CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL: VEHICLE_POSITIONS_URL,
}
# Main St's first two departures, DEV1 and LOC1, have vehicles; none of
# Central Station's express departures do.
BOARDS = (
    stop_board("main_st", "Main St", ["S1"]),
    stop_board("central", "Central Station", ["C1", "C2"], route_ids=["EXP"]),
    trip("to_central", ("Main St", ["S1"]), ("Central", ["C1", "C2"])),
)


def _serve(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve the schedule, no trip updates, and DEV1's and LOC1's buses.

    Their positions are exact in the 32-bit floats GTFS Realtime sends.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(TRIP_UPDATES_URL, content=trip_updates_message())
    aioclient_mock.get(
        VEHICLE_POSITIONS_URL,
        content=vehicle_positions_message(
            ("bus-3", "DEV1", 40.9990234375, -86.9990234375),
            ("bus-7", "LOC1", 40.9921875, -86.9921875),
        ),
    )


async def test_next_vehicle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test each board's first departure with a vehicle is tracked."""
    _serve(aioclient_mock)
    entry = url_feed(*BOARDS, **REALTIME)
    with only_platform(Platform.DEVICE_TRACKER):
        await setup_feed(hass, entry)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert hass.states.get("device_tracker.central_station_next_vehicle").state == (
        STATE_UNAVAILABLE
    )


async def test_next_vehicle_moves_on(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the tracker follows the next departure's vehicle once one leaves."""
    _serve(aioclient_mock)
    await setup_feed(hass, url_feed(*BOARDS, **REALTIME))
    state = hass.states.get("device_tracker.main_st_next_vehicle")
    assert state.attributes["trip_id"] == "DEV1"

    freezer.tick(timedelta(minutes=2, seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("device_tracker.main_st_next_vehicle")
    assert state.attributes["trip_id"] == "LOC1"
    assert state.attributes["latitude"] == 40.9921875


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_departure_vehicle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a departure with a vehicle tells where it is and how full."""
    _serve(aioclient_mock)
    await setup_feed(hass, url_feed(*BOARDS, **REALTIME))
    attributes = hass.states.get("sensor.main_st_second_departure").attributes
    assert attributes["vehicle_latitude"] == 40.9921875
    assert attributes["vehicle_longitude"] == -86.9921875
    assert attributes["occupancy_status"] == "many_seats_available"
    assert attributes["current_status"] == "in_transit_to"
    assert "vehicle_latitude" not in (
        hass.states.get("sensor.central_station_next_departure").attributes
    )


async def test_no_tracker_without_vehicle_positions(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed without a vehicle positions source has no trackers."""
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(*BOARDS))
    assert hass.states.get("device_tracker.main_st_next_vehicle") is None
