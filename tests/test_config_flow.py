"""Tests for finding feeds in the catalog."""

from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.const import (
    CONF_FEED_TYPE,
    CONF_GBFS_FEEDS,
    DOMAIN,
    FeedType,
)

from . import CATALOG_URL
from .gbfs import V3_URL, mock_feed

HOME = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 5000}
ALL_NEAR_HOME = [
    ("gbfs-broken", "Broken Bikes"),
    ("gbfs-example", "Example Bikes"),
    ("gbfs-mirror", "Example Bikes Mirror"),
    ("gbfs-scooters", "Example Scooters"),
    ("gbfs-unnamed", "gbfs-unnamed"),
]


async def _start_search(hass: HomeAssistant) -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "search"}
    )


async def _search(hass: HomeAssistant, location: dict[str, float] = HOME) -> Any:
    result = await _start_search(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCATION: location}
    )


def _gbfs_options(result: Any) -> list[tuple[str, str]]:
    selector = next(
        value
        for key, value in result["data_schema"].schema.items()
        if key == CONF_GBFS_FEEDS
    )
    return [(option["value"], option["label"]) for option in selector.config["options"]]


async def test_menu(hass: HomeAssistant) -> None:
    """Test the user step asks how to find the feed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["search", "gbfs_url"]


async def test_search_starts_at_home(hass: HomeAssistant) -> None:
    """Test the search circle starts at home with a 5 km radius."""
    result = await _start_search(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "search"
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == HOME
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_gbfs_systems(hass: HomeAssistant) -> None:
    """Test systems near home are listed, without unusable ones."""
    result = await _search(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "feeds"
    assert _gbfs_options(result) == ALL_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_default_radius(hass: HomeAssistant) -> None:
    """Test a circle without a radius gets the default one."""
    result = await _search(hass, {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0})
    assert _gbfs_options(result) == ALL_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_leaves_out_configured_systems(hass: HomeAssistant) -> None:
    """Test a system already added is left out; an ignored one is not."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_scooters"
    ).add_to_hass(hass)
    result = await _search(hass)
    assert _gbfs_options(result) == [
        option for option in ALL_NEAR_HOME if option[0] != "gbfs-example"
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_finds_nothing(hass: HomeAssistant) -> None:
    """Test a circle without usable systems asks for another one."""
    result = await _search(
        hass, {CONF_LATITUDE: -45.0, CONF_LONGITUDE: 170.0, CONF_RADIUS: 1000}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "search"
    assert result["errors"] == {"base": "no_feeds"}


@pytest.mark.parametrize(
    "serve",
    [
        pytest.param({"exc": ClientError()}, id="unreachable"),
        pytest.param({"text": "not an export"}, id="unreadable"),
    ],
)
async def test_search_cannot_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, serve: dict[str, Any]
) -> None:
    """Test a catalog that can't be read is reported."""
    aioclient_mock.get(CATALOG_URL, **serve)
    result = await _search(hass)
    assert result["step_id"] == "search"
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.usefixtures("mock_catalog")
async def test_search_unexpected_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an unexpected error is reported and logged."""
    with patch(
        "aiomobilitydatabase.feeds.PublicCatalog.get_gbfs_feeds",
        side_effect=RuntimeError,
    ):
        result = await _search(hass)
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected exception searching the catalog" in caplog.text


async def test_search_invalid_radius(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a radius of 0 is refused before the catalog is read."""
    result = await _search(
        hass, {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 0}
    )
    assert result["errors"] == {CONF_LOCATION: "invalid_radius"}
    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("mock_catalog")
@pytest.mark.parametrize("user_input", [{}, {CONF_GBFS_FEEDS: []}])
async def test_feeds_nothing_selected(
    hass: HomeAssistant, user_input: dict[str, Any]
) -> None:
    """Test submitting no picks asks for one."""
    result = await _search(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "feeds"
    assert result["errors"] == {"base": "nothing_selected"}


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_start_discovery_flows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test each pick is offered under Discovered."""
    mock_feed(aioclient_mock, "v3")
    mock_feed(aioclient_mock, "v3_dockless")
    result = await _search(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GBFS_FEEDS: ["gbfs-example", "gbfs-scooters"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered"
    assert result["description_placeholders"]["count"] == "2"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sorted(
        (
            flow["context"]["source"],
            flow["step_id"],
            flow["context"]["title_placeholders"]["name"],
        )
        for flow in hass.config_entries.flow.async_progress()
    ) == [
        (SOURCE_INTEGRATION_DISCOVERY, "discovery_confirm", "Example Bikes"),
        (SOURCE_INTEGRATION_DISCOVERY, "discovery_confirm", "Example Scooters"),
    ]
