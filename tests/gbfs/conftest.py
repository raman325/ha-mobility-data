"""Fixtures for the GBFS tests."""

from collections.abc import Iterator
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_STATION_ID,
    SUBENTRY_TYPE_STATION,
)

from . import DOCKLESS_URL, STATION_SUBENTRY_ID, V3_URL, mock_feed


@pytest.fixture
def mock_v3_feed(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve the v3 fixture system."""
    mock_feed(aioclient_mock, "v3")
    return aioclient_mock


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the v3 system with the Main St & 1st Ave station."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_STATION_ID: "s1"},
                subentry_id=STATION_SUBENTRY_ID,
                subentry_type=SUBENTRY_TYPE_STATION,
                title="Main St & 1st Ave",
                unique_id="s1",
            )
        ],
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_v3_feed: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up the v3 system.

    Time freezes first: freezing moves the loop's clock, so a poll timer
    set before it would fire at once, in the middle of the test.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
def mock_dockless_feed(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve the dockless fixture system."""
    mock_feed(aioclient_mock, "v3_dockless")
    return aioclient_mock


@pytest.fixture
def gbfs_without_entities() -> Iterator[None]:
    """Set up and unload GBFS systems without their entity platforms.

    So a test's own listeners are an area's only ones.
    """
    with patch.dict("custom_components.mobility_data.PLATFORMS", {FeedType.GBFS: []}):
        yield


@pytest.fixture
def dockless_entry() -> MockConfigEntry:
    """Return the dockless system without subentries."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL},
    )


@pytest.fixture
async def init_dockless(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    dockless_entry: MockConfigEntry,
    mock_dockless_feed: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up the dockless system.

    Time freezes first: freezing moves the loop's clock, so a poll timer
    set before it would fire at once, in the middle of the test.
    """
    dockless_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(dockless_entry.entry_id)
    await hass.async_block_till_done()
    return dockless_entry
