"""Tests for the entities of on-demand service."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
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

from custom_components.mobility_data.gtfs.const import CONF_ROUTE_IDS

from . import (
    HOSPITAL,
    MAIN_ST,
    NOW,
    STATIC_URL,
    on_demand,
    only_platform,
    serve_schedule,
    set_zone,
    setup_feed,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

# The on-demand service around Main St: the deviated route DEV1 between 08:05
# and 08:25, booked by phone until 08:25, then Dial-a-Ride (drop-off only)
# from 09:00 to 17:00, booked by the day before.
DOWNTOWN = on_demand(
    "downtown",
    "Downtown",
    {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1], CONF_RADIUS: 1000},
    "41.00000,-87.00000,1000",
)
TOWN = on_demand("town", "town", {CONF_ZONE: "zone.town"}, "zone.town")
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

    await _tick(hass, freezer, timedelta(minutes=20))
    assert hass.states.get("binary_sensor.downtown_available_now").state == STATE_OFF
    next_window = hass.states.get("sensor.downtown_next_window")
    assert next_window.state == "2026-12-07T15:00:00+00:00"
    assert next_window.attributes["route_id"] == "ZONE"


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

    Dial-a-Ride drops off downtown, booked by a rule with no drop-off
    message.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    await setup_feed(hass, url_feed(DOWNTOWN))
    await _tick(hass, freezer, timedelta(minutes=28))
    drop_off_only = hass.states.get("sensor.downtown_next_window").attributes
    assert drop_off_only["route_id"] == "ZONE"
    assert drop_off_only["drop_off_message"] == "Book by 5PM the business day before"
    assert "pickup_message" not in drop_off_only


async def test_following_a_zone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test service follows its zone when it moves, unavailable once it's gone.

    Moves are read at most every 10 seconds.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 500)
    await setup_feed(hass, url_feed(TOWN))
    assert hass.states.get("sensor.town_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )

    set_zone(hass, "zone.town", (40.7, -74.0), 500)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.town_next_window").state == STATE_UNKNOWN
    assert hass.states.get("binary_sensor.town_available_now").state == STATE_OFF

    hass.states.async_remove("zone.town")
    await _tick(hass, freezer, timedelta(seconds=10))
    assert hass.states.get("sensor.town_next_window").state == STATE_UNAVAILABLE
    assert (
        hass.states.get("binary_sensor.town_available_now").state == STATE_UNAVAILABLE
    )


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
