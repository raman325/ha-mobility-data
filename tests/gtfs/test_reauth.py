"""Tests for replacing the API key of a GTFS feed."""

import gc
from http import HTTPStatus
from unittest.mock import patch
import warnings

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import CONF_FEED_ID, CONF_STATIC_URL
from tests import serve_catalog

from . import ALERTS_URL, LATEST_URL, STATIC_URL, alerts_message, serve_schedule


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


async def _submit(
    hass: HomeAssistant, result: ConfigFlowResult, api_key: str
) -> ConfigFlowResult:
    """Enter a key in the reauth form and read the flow once its build ended."""
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: api_key}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "build"
    assert result["progress_action"] == "download"
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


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
    coordinator = init_catalog_entry.runtime_data.static
    result = await init_catalog_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["description_placeholders"] == {
        "name": "Example Transit – Buses",
        "url": "https://mobilitydatabase.org/feeds/gtfs/mdb-1",
    }
    result = await _submit(hass, result, " new ")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert _alerts_requested(aioclient_mock, "new")
    assert init_catalog_entry.data[CONF_API_KEY] == "new"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.state is ConfigEntryState.LOADED
    assert init_catalog_entry.runtime_data.static is not coordinator


async def test_reauth_same_api_key_reloads(
    hass: HomeAssistant,
    init_catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test entering the stored key again reloads the feed.

    The producer may accept it again; the update listener reloads only when
    the data changed.
    """
    aioclient_mock.get(f"{ALERTS_URL}?key=old", content=alerts_message("Detour"))
    coordinator = init_catalog_entry.runtime_data.static
    result = await init_catalog_entry.start_reauth_flow(hass)
    result = await _submit(hass, result, "old")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.data[CONF_API_KEY] == "old"
    assert init_catalog_entry.state is ConfigEntryState.LOADED
    assert init_catalog_entry.runtime_data.static is not coordinator


async def test_reauth_entry_not_loaded(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    mock_catalog_feed: AiohttpClientMocker,
) -> None:
    """Test a new key for an entry that isn't loaded sets it up."""
    mock_catalog_feed.get(f"{ALERTS_URL}?key=new", content=alerts_message("Detour"))
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await _submit(hass, result, "new")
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
    coordinator = init_catalog_entry.runtime_data.static
    result = await init_catalog_entry.start_reauth_flow(hass)
    result = await _submit(hass, result, "wrong")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["errors"] == {"base": "invalid_auth"}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_catalog_entry.data[CONF_API_KEY] == "old"
    assert init_catalog_entry.state is ConfigEntryState.LOADED
    assert init_catalog_entry.runtime_data.static is coordinator


async def test_reauth_build_failed(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a feed that can't be opened to check the key says why, and stays.

    Aborting would drop the reauth prompt while the entry stays broken, so
    the form is shown again and a later try can succeed.
    """
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await _submit(hass, result, "new")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["errors"] == {"base": "build_failed"}
    assert "404" in result["description_placeholders"]["error"]
    assert catalog_entry.data[CONF_API_KEY] == "old"

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    aioclient_mock.get(f"{ALERTS_URL}?key=new", content=alerts_message("Detour"))
    result = await _submit(hass, result, "new")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert catalog_entry.data[CONF_API_KEY] == "new"
    assert catalog_entry.state is ConfigEntryState.LOADED


async def test_reauth_unexpected_error(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected error checking the key is logged and says so."""

    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    with patch(
        "custom_components.mobility_data.config_flow.async_open_feed",
        side_effect=RuntimeError,
    ):
        result = await _submit(hass, result, "new")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected exception building a GTFS schedule" in caplog.text
    assert catalog_entry.data[CONF_API_KEY] == "old"


async def test_reauth_url_entry_not_supported(hass: HomeAssistant) -> None:
    """Test an entry added by URL can't take a key, so reauth aborts."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit",
        unique_id=STATIC_URL,
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_STATIC_URL: STATIC_URL},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_not_supported"


async def test_entry_removed_after_the_reauth_build(
    hass: HomeAssistant,
    init_catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test removing the entry closes the schedule its reauth flow built."""
    aioclient_mock.get(f"{ALERTS_URL}?key=new", content=alerts_message("Detour"))
    result = await init_catalog_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        await hass.config_entries.async_remove(init_catalog_entry.entry_id)
        await hass.async_block_till_done()
        gc.collect()
    assert not hass.config_entries.flow.async_progress()
    # An index dropped without being closed warns of its open database.
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


async def test_reauth_refused_schedule_is_a_failed_build(
    hass: HomeAssistant,
    catalog_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a refused schedule, which the key doesn't go to, says why.

    It isn't shown as a refused key.
    """
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.FORBIDDEN)
    catalog_entry.add_to_hass(hass)
    result = await catalog_entry.start_reauth_flow(hass)
    result = await _submit(hass, result, "new")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_api_key"
    assert result["errors"] == {"base": "download_refused"}
    assert result["description_placeholders"]["refused_url"] == LATEST_URL
    assert result["description_placeholders"]["status"] == "403"
    assert catalog_entry.data[CONF_API_KEY] == "old"
