"""Tests for replacing the API key of a GTFS feed."""

import asyncio
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import CONF_FEED_ID
from tests import serve_catalog

from . import ALERTS_URL, LATEST_URL, alerts_message


@pytest.fixture
def catalog_entry() -> MockConfigEntry:
    """Return mdb-1 with an API key."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_FEED_ID: "mdb-1",
            CONF_API_KEY: "old",
        },
    )


def _alerts_requested(aioclient_mock: AiohttpClientMocker, api_key: str) -> bool:
    """Return whether the service alerts were requested with a key."""
    return any(
        str(url) == f"{ALERTS_URL}?key={api_key}"
        for _, url, _, _ in aioclient_mock.mock_calls
    )


async def test_reauth_replaces_the_api_key(
    hass: HomeAssistant,
    init_catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a new key replaces the refused one and reloads the feed.

    The form links the feed's catalog page, which lists its realtime feeds,
    and the producer is asked whether it takes the key before it is saved.
    """
    aioclient_mock.get(f"{ALERTS_URL}?key=new", content=alerts_message("Detour"))
    coordinator = init_catalog_entry.runtime_data
    result = await init_catalog_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["description_placeholders"] == {
        "name": "Example Transit – Buses",
        "url": "https://mobilitydatabase.org/feeds/gtfs/mdb-1",
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: " new "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert _alerts_requested(aioclient_mock, "new")
    assert init_catalog_entry.data[CONF_API_KEY] == "new"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.state is ConfigEntryState.LOADED
    assert init_catalog_entry.runtime_data is not coordinator


async def test_reauth_entry_not_loaded(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    mock_catalog_feed: AiohttpClientMocker,
) -> None:
    """Test a new key for an entry that isn't loaded sets it up."""
    mock_catalog_feed.get(f"{ALERTS_URL}?key=new", content=alerts_message("Detour"))
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new"}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert catalog_entry.data[CONF_API_KEY] == "new"
    assert catalog_entry.state is ConfigEntryState.LOADED


async def test_reauth_invalid_api_key(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test a new key that isn't printable ASCII is refused."""
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "nëw"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "invalid_api_key"}
    assert catalog_entry.data[CONF_API_KEY] == "old"


async def test_reauth_refused_api_key(
    hass: HomeAssistant,
    init_catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a key the producer refuses is asked for again, and nothing changes."""
    aioclient_mock.get(f"{ALERTS_URL}?key=wrong", status=HTTPStatus.UNAUTHORIZED)
    coordinator = init_catalog_entry.runtime_data
    result = await init_catalog_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["errors"] == {"base": "invalid_auth"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.data[CONF_API_KEY] == "old"
    assert init_catalog_entry.state is ConfigEntryState.LOADED
    assert init_catalog_entry.runtime_data is coordinator


async def test_reauth_cannot_connect(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a feed that can't be opened to check the key says so."""
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert catalog_entry.data[CONF_API_KEY] == "old"


async def test_reauth_unexpected_error(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test an unexpected error checking the key says so."""

    async def fail(*_: Any) -> None:
        await asyncio.sleep(0)
        raise RuntimeError

    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    with patch("custom_components.mobility_data.config_flow.async_open_feed", fail):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert catalog_entry.data[CONF_API_KEY] == "old"
