"""Tests for what the recorder keeps of a GTFS feed's entities."""

from collections.abc import AsyncGenerator
from datetime import timedelta

import pytest
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.core import HomeAssistant

from . import NOW, setup_feed, url_feed
from .test_alerts import BOARDS, REALTIME, serve_alerts

pytestmark = pytest.mark.freeze_time(NOW)


# The recorder must be set up before Home Assistant, so these autouse
# fixtures, which need Home Assistant, ask for it first here.


@pytest.fixture(autouse=True)
def home_location(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Put home at the Main St & 1st Ave station."""
    hass.config.latitude = 40.7
    hass.config.longitude = -74.0


@pytest.fixture(autouse=True)
async def finish_reloads(
    recorder_mock: Recorder, hass: HomeAssistant
) -> AsyncGenerator[None]:
    """Let the reloads a test started open their feeds before it ends."""
    yield
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_alerts_not_recorded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the alerts attributes aren't recorded: an agency's can be too large."""
    serve_alerts(aioclient_mock)
    await setup_feed(hass, url_feed(*BOARDS, **REALTIME))
    await async_wait_recording_done(hass)
    states = await hass.async_add_executor_job(
        get_significant_states,
        hass,
        NOW - timedelta(minutes=1),
        None,
        ["sensor.flex_transit_active_alerts", "sensor.main_st_service_alerts"],
    )
    assert len(states) == 2
    for entity_states in states.values():
        for state in entity_states:
            assert state.attributes
            assert "alerts" not in state.attributes
