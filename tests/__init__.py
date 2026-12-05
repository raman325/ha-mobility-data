"""Tests for the MobilityData (GTFS & GBFS) integration."""

from pytest_homeassistant.common import load_fixture
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.mobility_data.const import DOMAIN

CATALOG_URL = "https://files.mobilitydatabase.org/feeds_v2.csv"


def serve_catalog(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve the catalog fixture as the public export."""
    aioclient_mock.get(CATALOG_URL, text=load_fixture("feeds_v2.csv", DOMAIN))
