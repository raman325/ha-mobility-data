"""Tests for adding GTFS feeds."""

import asyncio
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    EVENT_DATA_ENTRY_FLOW_PROGRESSED,
    FlowResultType,
)

from custom_components.mobility_data.client import cache_dir
from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import CONF_FEED_ID
from tests import serve_catalog

from . import LATEST_URL, start_discovery

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_discovery_builds_the_schedule(hass: HomeAssistant) -> None:
    """Test a picked feed is confirmed, then its schedule built, then added.

    The build shows each phase and how far it got; the schedule's index is
    left in the cache directory for setup.
    """
    result = await start_discovery(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": "Example Transit – Buses"}
    flow_id = result["flow_id"]

    fractions = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE)
    # Read the flow again when it says it changed, as the frontend does.
    phases: list[str] = []

    async def async_read_flow() -> None:
        result = await hass.config_entries.flow.async_configure(flow_id)
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            phases.append(result["progress_action"])

    @callback
    def async_flow_changed(event: Event[dict[str, Any]]) -> None:
        if event.data["flow_id"] == flow_id and event.data.get("refresh"):
            hass.async_create_task(async_read_flow())

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, async_flow_changed)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "build"
    assert result["progress_action"] == "download"
    await hass.async_block_till_done()

    assert "index" in phases
    assert fractions
    assert all(0 <= event.data["progress"] <= 1 for event in fractions)
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.title == "Example Transit – Buses"
    assert entry.unique_id == "mdb-1"
    assert entry.data == {CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"}
    assert (cache_dir(hass) / "mdb-1").is_dir()


async def _confirm_and_build(hass: HomeAssistant) -> Any:
    result = await start_discovery(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def test_discovery_build_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a schedule that can't be downloaded aborts, saying why."""
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "build_failed"
    assert "404" in result["description_placeholders"]["error"]
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_discovery_build_unexpected_error(hass: HomeAssistant) -> None:
    """Test an unexpected error building the schedule aborts."""

    async def fail(*_: Any) -> None:
        await asyncio.sleep(0)
        raise RuntimeError

    with patch("custom_components.mobility_data.config_flow.async_open_feed", fail):
        result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_discovery_already_configured(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test a feed already added isn't offered again."""
    catalog_entry.add_to_hass(hass)
    result = await start_discovery(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_discovery_ignored_feed_is_offered(hass: HomeAssistant) -> None:
    """Test a feed the user ignored is offered when picked, and replaces the ignore."""
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="mdb-1").add_to_hass(
        hass
    )
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.source != SOURCE_IGNORE
