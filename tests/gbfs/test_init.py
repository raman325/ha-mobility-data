"""Tests for setting up the GBFS integration."""

from http import HTTPStatus
import logging
from types import MappingProxyType

from aiohttp import ClientError, encode_basic_auth
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryDataWithId,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
    CONF_ZONE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_STATION_ID,
    SUBENTRY_TYPE_AREA,
    SUBENTRY_TYPE_STATION,
)

from . import BASE_URL, STATION_SUBENTRY_ID, V2_URL, V3_URL, mock_feed


@pytest.mark.usefixtures("init_integration")
async def test_setup_and_unload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the entry loads and unloads."""
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(V3_URL, id="discovery"),
        pytest.param(f"{BASE_URL}/v3/station_status.json", id="first_refresh"),
    ],
)
async def test_setup_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    url: str,
) -> None:
    """Test connection errors during setup retry later."""
    # Registered first, so it wins over the feed mock of the same URL.
    aioclient_mock.get(url, exc=ClientError())
    mock_feed(aioclient_mock, "v3")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(V3_URL, id="discovery"),
        pytest.param(f"{BASE_URL}/v3/station_status.json", id="first_refresh"),
    ],
)
async def test_setup_refused_retries_without_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    url: str,
) -> None:
    """Test a refused system (401/403) retries setup and asks for nothing.

    Credentials of a GBFS system are part of its URL, which reconfiguring
    changes; a reauth flow has nothing to ask for. The refusal can be
    passing.
    """
    aioclient_mock.get(url, status=HTTPStatus.FORBIDDEN)
    mock_feed(aioclient_mock, "v3")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    ("url", "credentials"),
    [
        pytest.param(V2_URL, False, id="no_credentials"),
        pytest.param(
            V2_URL.replace("https://", "https://rider:secret@"), True, id="credentials"
        ),
    ],
)
async def test_refused_system_says_what_was_refused(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    url: str,
    credentials: bool,
) -> None:
    """Test a refusal at setup, at a refresh or of the vehicles names its URL.

    It says the credentials were refused only when the URL carried some.
    """
    refused = (
        "refused the request (403)"
        if not credentials
        else "refused the credentials in the feed's URL (403)"
    )
    station_status = f"{BASE_URL}/v2/station_status.json"
    vehicles = f"{BASE_URL}/v2/free_bike_status.json"
    aioclient_mock.get(V2_URL, status=HTTPStatus.FORBIDDEN)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Gare Bikes",
        unique_id="old_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
        subentries_data=[
            ConfigSubentryDataWithId(
                data={
                    CONF_LATITUDE: 48.84,
                    CONF_LONGITUDE: 2.37,
                    CONF_RADIUS: 500,
                },
                subentry_id="area",
                subentry_type=SUBENTRY_TYPE_AREA,
                title="Gare",
                unique_id=None,
            )
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == f"Error reading GBFS system: {V2_URL} {refused}"

    aioclient_mock.clear_requests()
    aioclient_mock.get(vehicles, status=HTTPStatus.FORBIDDEN)
    mock_feed(aioclient_mock, "v2")
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert f"Vehicles of Gare Bikes are unavailable: {vehicles} {refused}" in (
        caplog.text
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(station_status, status=HTTPStatus.FORBIDDEN)
    mock_feed(aioclient_mock, "v2")
    await entry.runtime_data.async_refresh()
    assert str(entry.runtime_data.last_exception) == (
        f"Error fetching GBFS data: {station_status} {refused}"
    )


async def test_credentials_in_the_url_reach_every_file(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test setup and each refresh send the URL's credentials to every file.

    Not only to gbfs.json: a system protecting its feed protects the files it
    lists too. They go as Basic auth, percent-escapes decoded, and never in
    the URL asked for.
    """
    mock_feed(aioclient_mock, "v3")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="example_bikes",
        data={
            CONF_FEED_TYPE: FeedType.GBFS,
            CONF_URL: V3_URL.replace("https://", "https://rider:s%40cret@"),
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    paths = {url.path for _, url, _, _ in aioclient_mock.mock_calls}
    assert paths >= {
        "/v3/gbfs.json",
        "/v3/system_information.json",
        "/v3/station_information.json",
        "/v3/station_status.json",
    }
    for _, url, _, headers in aioclient_mock.mock_calls:
        assert url.user is None
        assert headers["Authorization"] == encode_basic_auth("rider", "s@cret")


@pytest.mark.usefixtures("mock_v3_feed")
async def test_setup_fails_when_the_url_serves_another_system(
    hass: HomeAssistant,
) -> None:
    """Test an entry whose URL now serves a different system fails to set up.

    The reason names the URL without the credentials it carries.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other Bikes",
        unique_id="other_bikes",
        data={
            CONF_FEED_TYPE: FeedType.GBFS,
            CONF_URL: V3_URL.replace("https://", "https://rider:secret@"),
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == (
        f"{V3_URL} now serves a different GBFS system (example_bikes, not "
        "other_bikes). Use Reconfigure to point this entry at its system's "
        "URL, or remove it"
    )


@pytest.mark.usefixtures("init_integration")
async def test_adding_station_reloads(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a new station subentry gets its sensors."""
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({CONF_STATION_ID: "s2"}),
            subentry_type=SUBENTRY_TYPE_STATION,
            title="Park Ave & 2nd St",
            unique_id="s2",
        ),
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.park_ave_2nd_st_vehicles_available").state == "1"


@pytest.mark.usefixtures("init_integration")
async def test_removing_station_drops_its_entities_and_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test removing a station subentry reloads and drops only that station."""
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({CONF_STATION_ID: "s2"}),
            subentry_type=SUBENTRY_TYPE_STATION,
            title="Park Ave & 2nd St",
            unique_id="s2",
        ),
    )
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, "example_bikes_s1"), mock_config_entry.entry_id
    )

    hass.config_entries.async_remove_subentry(mock_config_entry, STATION_SUBENTRY_ID)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.main_st_1st_ave_vehicles_available") is None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "example_bikes_s1"), mock_config_entry.entry_id
        )
        is None
    )
    assert hass.states.get("sensor.park_ave_2nd_st_vehicles_available") is not None
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, "example_bikes_s2"), mock_config_entry.entry_id
    )


async def test_vehicles_fetched_only_for_areas(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_dockless: MockConfigEntry,
) -> None:
    """Test vehicles are fetched while an area subentry exists, not otherwise.

    Adding the area adds its closest-vehicle trackers, the 2nd and 3rd
    disabled; removing it removes its device, sensors and trackers.
    """
    trackers = (
        "device_tracker.near_home_closest_vehicle",
        "device_tracker.near_home_2nd_closest_vehicle",
        "device_tracker.near_home_3rd_closest_vehicle",
    )
    vehicle_url = f"{BASE_URL}/v3_dockless/vehicle_status.json"

    def vehicle_calls() -> int:
        return sum(str(call[1]) == vehicle_url for call in aioclient_mock.mock_calls)

    assert vehicle_calls() == 0
    assert init_dockless.runtime_data.data.vehicles is None
    caplog.clear()
    hass.config_entries.async_add_subentry(
        init_dockless,
        ConfigSubentry(
            data=MappingProxyType(
                {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
            ),
            subentry_type=SUBENTRY_TYPE_AREA,
            title="Near home",
            unique_id="40.70000,-74.00000,500",
        ),
    )
    await hass.async_block_till_done()
    assert init_dockless.state is ConfigEntryState.LOADED
    assert vehicle_calls() > 0
    assert init_dockless.runtime_data.data.vehicles
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    closest, second, third = trackers
    assert (state := hass.states.get(closest)) is not None
    assert state.state != STATE_UNAVAILABLE
    for entity_id in (second, third):
        assert hass.states.get(entity_id) is None
        assert (entity := entity_registry.async_get(entity_id)) is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    (subentry_id,) = init_dockless.subentries
    area_device = (DOMAIN, f"example_scooters_area_{subentry_id}")
    assert device_registry.async_get_device_by_identifier(
        area_device, init_dockless.entry_id
    )
    hass.config_entries.async_remove_subentry(init_dockless, subentry_id)
    await hass.async_block_till_done()
    assert init_dockless.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.near_home_vehicles_available") is None
    for entity_id in trackers:
        assert hass.states.get(entity_id) is None
        assert entity_registry.async_get(entity_id) is None
    assert (
        device_registry.async_get_device_by_identifier(
            area_device, init_dockless.entry_id
        )
        is None
    )
    assert init_dockless.runtime_data.data.vehicles is None
    calls = vehicle_calls()
    await init_dockless.runtime_data.async_refresh()
    assert vehicle_calls() == calls


async def test_vehicles_not_fetched_for_unplaced_areas(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_dockless: MockConfigEntry,
) -> None:
    """Test a system whose only area is unplaced fetches no vehicles.

    An unplaced area shows nothing, and placing it again reloads the entry.
    """
    vehicle_url = f"{BASE_URL}/v3_dockless/vehicle_status.json"

    def vehicle_calls() -> int:
        return sum(str(call[1]) == vehicle_url for call in aioclient_mock.mock_calls)

    hass.config_entries.async_add_subentry(
        init_dockless,
        ConfigSubentry(
            data=MappingProxyType({CONF_ZONE: "zone.gone"}),
            subentry_type=SUBENTRY_TYPE_AREA,
            title="Work",
            unique_id="zone.gone",
        ),
    )
    await hass.async_block_till_done()
    assert init_dockless.state is ConfigEntryState.LOADED
    assert init_dockless.runtime_data.data.vehicles is None
    await init_dockless.runtime_data.async_refresh()
    assert vehicle_calls() == 0
    assert init_dockless.runtime_data.data.vehicles is None


async def test_vehicle_failure_keeps_stations(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing vehicle file doesn't fail the update, and is logged once."""
    caplog.set_level(
        logging.INFO, logger="custom_components.mobility_data.gbfs.coordinator"
    )
    # Registered first, so it wins over the fixture mock of the same URL.
    aioclient_mock.get(f"{BASE_URL}/v2/free_bike_status.json", status=500)
    mock_feed(aioclient_mock, "v2")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="old_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V2_URL},
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 5000},
                subentry_id="area_a",
                subentry_type=SUBENTRY_TYPE_AREA,
                title="Near home",
                unique_id="area",
            )
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def messages(text: str) -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.INFO and text in record.getMessage()
        ]

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.data.vehicles is None
    assert entry.runtime_data.data.stations
    assert len(messages("are unavailable")) == 1

    # A manual refresh; a failure that persists isn't logged again.
    await entry.runtime_data.async_refresh()
    assert len(messages("are unavailable")) == 1

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v2")
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.vehicles
    assert len(messages("are available again")) == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE_URL}/v2/free_bike_status.json", status=500)
    mock_feed(aioclient_mock, "v2")
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.vehicles is None
    assert len(messages("are unavailable")) == 2
