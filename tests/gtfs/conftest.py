"""Fixtures for the GTFS tests."""

from collections.abc import Generator
from unittest.mock import PropertyMock, patch

from aiomobilitydatabase.feeds import TransitFeedHandle
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import CONF_FEED_ID, CONF_STATIC_URL
from tests import serve_catalog

from . import LATEST_URL, STATIC_URL, serve_schedule


@pytest.fixture
def catalog_entry() -> MockConfigEntry:
    """Return the catalog's mdb-1 feed."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Transit – Buses",
        unique_id="mdb-1",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"},
    )


@pytest.fixture
def mock_catalog_feed(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve the catalog and mdb-1's latest dataset, the fixture feed."""
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, etag='"v1"')
    return aioclient_mock


@pytest.fixture
async def init_catalog_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    catalog_entry: MockConfigEntry,
    mock_catalog_feed: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up mdb-1 and wait until its feed opened.

    Time freezes first: freezing moves the loop's clock, so a poll timer
    set before it would fire at once, in the middle of the test.
    """
    catalog_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(catalog_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return catalog_entry


@pytest.fixture
def url_entry() -> MockConfigEntry:
    """Return the fixture feed added by its schedule URL alone."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Flex Transit",
        unique_id=STATIC_URL,
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_STATIC_URL: STATIC_URL},
    )


@pytest.fixture
async def init_url_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    url_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set up the feed added by URL and wait until it opened.

    Time freezes first: freezing moves the loop's clock, so a poll timer
    set before it would fire at once, in the middle of the test.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    url_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(url_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return url_entry


@pytest.fixture
def no_stop_scan() -> Generator[None]:
    """Fail on a read of every stop of a feed: whole stations come by id."""
    with patch.object(
        TransitFeedHandle,
        "stops",
        new_callable=PropertyMock,
        side_effect=AssertionError("every stop of the feed was read"),
    ):
        yield
