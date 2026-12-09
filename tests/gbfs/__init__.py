"""Tests for GBFS feeds."""

from collections.abc import Callable
from typing import Any

from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_object_fixture,
    get_fixture_path,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigFlowResult,
    ConfigSubentryDataWithId,
)
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_RADIUS, CONF_URL
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import SUBENTRY_TYPE_AREA

BASE_URL = "https://gbfs.example.com"
V3_URL = f"{BASE_URL}/v3/gbfs.json"
V2_URL = f"{BASE_URL}/v2/gbfs.json"
V2_DOCKLESS_URL = f"{BASE_URL}/v2_dockless/gbfs.json"
MIXED_URL = f"{BASE_URL}/v3_mixed/gbfs.json"
DOCKLESS_URL = f"{BASE_URL}/v3_dockless/gbfs.json"
MIRROR_URL = "https://mirror.example.com/v3/gbfs.json"
STATION_SUBENTRY_ID = "station_s1"

DOCUMENTS = (
    "gbfs",
    "system_information",
    "station_information",
    "station_status",
    "vehicle_types",
    "vehicle_status",
    "free_bike_status",
)


def mock_feed(aioclient_mock: AiohttpClientMocker, version: str) -> None:
    """Serve every document of a fixture system."""
    for name in DOCUMENTS:
        if get_fixture_path(f"gbfs/{version}/{name}.json", DOMAIN).exists():
            aioclient_mock.get(
                f"{BASE_URL}/{version}/{name}.json",
                text=load_fixture(f"gbfs/{version}/{name}.json", DOMAIN),
            )


async def serve_edited_feed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    edits: dict[str, Callable[[dict[str, Any]], None]],
    version: str = "v3",
) -> None:
    """Serve a v3 fixture system with some documents edited in place."""
    aioclient_mock.clear_requests()
    # Registered first, so they win over the fixture mocks of the same URLs.
    for name, edit in edits.items():
        document = await async_load_json_object_fixture(
            hass, f"gbfs/{version}/{name}.json", DOMAIN
        )
        edit(document)
        aioclient_mock.get(f"{BASE_URL}/{version}/{name}.json", json=document)
    mock_feed(aioclient_mock, version)


async def start_gbfs_url_flow(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a user flow and pick adding a system by its URL."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "gbfs_url"}
    )


HOME_AREA = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
DOCKLESS_VEHICLES_URL = f"{BASE_URL}/v3_dockless/vehicle_status.json"
DOCKLESS_TYPES_URL = f"{BASE_URL}/v3_dockless/vehicle_types.json"


def area_subentry(
    title: str, data: dict[str, Any], subentry_id: str = "area_1"
) -> ConfigSubentryDataWithId:
    """Return an area subentry."""
    return ConfigSubentryDataWithId(
        data=data,
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_AREA,
        title=title,
        unique_id=subentry_id,
    )


async def setup_dockless(
    hass: HomeAssistant, *areas: ConfigSubentryDataWithId
) -> MockConfigEntry:
    """Set up the dockless system (served by the caller) with the areas."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL},
        subentries_data=list(areas),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
