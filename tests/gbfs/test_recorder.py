"""Tests for what the recorder keeps of a GBFS system's entities."""

from datetime import timedelta
from typing import Any

import pytest
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import HOME_AREA, area_subentry, serve_edited_feed, setup_dockless

CLOSEST = "device_tracker.near_home_closest_vehicle"


@pytest.fixture(autouse=True)
def home_location(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Put home at the Main St & 1st Ave station, once the recorder is set up.

    Overrides the shared autouse fixture, which asks for Home Assistant
    alone: the recorder must be set up before Home Assistant, so this one
    asks for the recorder first.
    """
    hass.config.latitude = 40.7
    hass.config.longitude = -74.0


def _rent_sc1_on_the_web(document: dict[str, Any]) -> None:
    for vehicle in document["data"]["vehicles"]:
        if vehicle["vehicle_id"] == "sc1":
            vehicle["rental_uris"] = {"web": "https://example.com/web/sc1"}


async def test_rental_uris_not_recorded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the closest tracker's rental links aren't recorded; the rest is."""
    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": _rent_sc1_on_the_web}, "v3_dockless"
    )
    start = dt_util.utcnow() - timedelta(minutes=1)
    await setup_dockless(hass, area_subentry("Near home", HOME_AREA))
    assert "rental_uris" in hass.states.get(CLOSEST).attributes
    await async_wait_recording_done(hass)
    states = await hass.async_add_executor_job(
        get_significant_states, hass, start, None, [CLOSEST]
    )
    assert states[CLOSEST]
    for state in states[CLOSEST]:
        assert "rental_uris" not in state.attributes
        assert state.attributes["distance"] == 111.2
