"""Tests for the GBFS sensors."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.device_tracker import DeviceTrackerEntityStateAttribute
from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.area import vehicles_in
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    CONF_STATION_ID,
    SUBENTRY_TYPE_AREA,
    SUBENTRY_TYPE_STATION,
    UPDATE_INTERVAL,
)

from . import (
    BASE_URL,
    DOCKLESS_URL,
    MIXED_URL,
    V2_URL,
    V3_URL,
    mock_feed,
    serve_edited_feed,
)

MAIN_ST = "sensor.main_st_1st_ave"


def _station(station_id: str, title: str) -> ConfigSubentryDataWithId:
    return ConfigSubentryDataWithId(
        data={CONF_STATION_ID: station_id},
        subentry_id=f"station_{station_id}",
        subentry_type=SUBENTRY_TYPE_STATION,
        title=title,
        unique_id=station_id,
    )


@pytest.mark.usefixtures("init_integration")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a docked station with classic bikes and e-bikes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("version", "url", "system_id", "stations"),
    [
        pytest.param(
            "v3", V3_URL, "example_bikes", [("s2", "Park Ave & 2nd St")], id="virtual"
        ),
        pytest.param(
            "v3", V3_URL, "example_bikes", [("s3", "River Rd")], id="uninstalled"
        ),
        pytest.param(
            "v3", V3_URL, "example_bikes", [("gone", "Gone St")], id="removed_from_feed"
        ),
        pytest.param(
            "v2", V2_URL, "old_bikes", [("a", "Gare")], id="without_vehicle_types"
        ),
        pytest.param(
            "v3_mixed",
            MIXED_URL,
            "mixed_bikes",
            [("m1", "Mixed One"), ("m2", "Mixed Two")],
            id="every_form_factor",
        ),
    ],
)
async def test_station_variants(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
    version: str,
    url: str,
    system_id: str,
    stations: list[tuple[str, str]],
) -> None:
    """Test the sensors of stations in the different feed shapes."""
    mock_feed(aioclient_mock, version)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Variant Bikes",
        unique_id=system_id,
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
        subentries_data=[_station(*station) for station in stations],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_poll_failure_and_recovery(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors go unavailable when polling fails and recover after."""
    entity_id = f"{MAIN_ST}_vehicles_available"
    assert hass.states.get(entity_id).state == "5"

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://gbfs.example.com/v3/station_status.json", exc=ClientError()
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == "5"


async def test_station_missing_from_status(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a station without a status row is unavailable."""

    def drop_s2(document: dict[str, Any]) -> None:
        document["data"]["stations"] = [
            station
            for station in document["data"]["stations"]
            if station["station_id"] != "s2"
        ]

    await serve_edited_feed(hass, aioclient_mock, {"station_status": drop_s2})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Variant Bikes",
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
        subentries_data=[_station("s2", "Park Ave & 2nd St")],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_new_vehicle_type_counts_in_its_group(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle type added to the feed counts without a reload."""
    entity_id = f"{MAIN_ST}_e_bikes"
    assert hass.states.get(entity_id).state == "2"

    def add_type(document: dict[str, Any]) -> None:
        document["data"]["vehicle_types"].append(
            {
                "vehicle_type_id": "ebike_xl",
                "form_factor": "bicycle",
                "propulsion_type": "electric",
            }
        )

    def count_type(document: dict[str, Any]) -> None:
        document["data"]["stations"][0]["vehicle_types_available"].append(
            {"vehicle_type_id": "ebike_xl", "count": 4}
        )

    await serve_edited_feed(
        hass,
        aioclient_mock,
        {"vehicle_types": add_type, "station_status": count_type},
    )
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "6"


async def test_docks_sensor_for_station_without_status_at_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a docked station without a status row still gets a docks sensor."""

    def drop_s1(document: dict[str, Any]) -> None:
        document["data"]["stations"] = [
            station
            for station in document["data"]["stations"]
            if station["station_id"] != "s1"
        ]

    await serve_edited_feed(hass, aioclient_mock, {"station_status": drop_s1})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Variant Bikes",
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
        subentries_data=[_station("s1", "Main St & 1st Ave")],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = f"{MAIN_ST}_docks_available"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "5"


@pytest.mark.usefixtures("init_integration")
async def test_empty_vehicle_breakdown_counts_zero(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty per-type breakdown means no vehicles, not unknown."""

    def empty_station(document: dict[str, Any]) -> None:
        station = document["data"]["stations"][0]
        station["num_vehicles_available"] = 0
        station["vehicle_types_available"] = []

    await serve_edited_feed(hass, aioclient_mock, {"station_status": empty_station})
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(f"{MAIN_ST}_classic_bikes").state == "0"
    assert hass.states.get(f"{MAIN_ST}_e_bikes").state == "0"


HOME_AREA = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
WORK_AREA = {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500}


def _area(title: str, data: dict[str, Any], unique_id: str) -> ConfigSubentryDataWithId:
    return ConfigSubentryDataWithId(
        data=data,
        subentry_id="area_1",
        subentry_type=SUBENTRY_TYPE_AREA,
        title=title,
        unique_id=unique_id,
    )


async def _setup(
    hass: HomeAssistant,
    url: str,
    system_id: str,
    subentries: list[ConfigSubentryDataWithId],
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Area Bikes",
        unique_id=system_id,
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
        subentries_data=subentries,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of an area in a dockless system."""
    with patch.dict(
        "custom_components.mobility_data.PLATFORMS",
        {FeedType.GBFS: [Platform.SENSOR]},
    ):
        entry = await _setup(
            hass,
            DOCKLESS_URL,
            "example_scooters",
            [_area("Near home", HOME_AREA, "40.70000,-74.00000,500")],
        )
        await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    assert hass.states.get("sensor.near_home_vehicles_available").state == "3"
    assert hass.states.get("sensor.near_home_scooters").state == "2"
    assert hass.states.get("sensor.near_home_e_bikes").state == "1"
    nearest = hass.states.get("sensor.near_home_nearest_vehicle")
    assert float(nearest.state) == pytest.approx(111.2, abs=0.1)


async def test_area_sensors_from_free_bike_status(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a GBFS 2.x area, without vehicle types, counts its bikes."""
    mock_feed(aioclient_mock, "v2")
    gare = {CONF_LATITUDE: 48.84, CONF_LONGITUDE: 2.37, CONF_RADIUS: 500}
    await _setup(hass, V2_URL, "old_bikes", [_area("Near Gare", gare, "gare")])
    assert hass.states.get("sensor.near_gare_vehicles_available").state == "1"
    assert hass.states.get("sensor.near_gare_scooters") is None
    nearest = hass.states.get("sensor.near_gare_nearest_vehicle")
    assert float(nearest.state) == pytest.approx(111.2, abs=0.1)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_follows_its_zone(hass: HomeAssistant) -> None:
    """Test an area following a zone re-counts when the zone moves or goes away.

    The area keeps the radius picked when the zone is resized.
    """
    work = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ATTR_FRIENDLY_NAME: "Work",
    }
    hass.states.async_set(
        "zone.work", "0", {**work, ZoneEntityStateAttribute.RADIUS: 500}
    )
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Work", WORK_AREA, "zone.work,500")],
    )
    count = "sensor.work_vehicles_available"
    nearest = "sensor.work_nearest_vehicle"
    assert hass.states.get(count).state == "3"

    hass.states.async_set(
        "zone.work", "0", {**work, ZoneEntityStateAttribute.RADIUS: 150}
    )
    await hass.async_block_till_done()
    assert hass.states.get(count).state == "3"

    moved = {
        **work,
        EntityStateAttribute.LATITUDE: 40.72,
        ZoneEntityStateAttribute.RADIUS: 150,
    }
    hass.states.async_set("zone.work", "0", moved)
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(0.0, abs=0.1)

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    assert hass.states.get(count).state == STATE_UNAVAILABLE

    hass.states.async_set(
        "zone.work", "0", {**work, ZoneEntityStateAttribute.RADIUS: 500}
    )
    await hass.async_block_till_done()
    assert hass.states.get(count).state == "3"


async def test_area_sensors_unavailable_without_vehicles(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test area sensors are unavailable while the vehicle fetch fails."""
    aioclient_mock.get("https://gbfs.example.com/v2/free_bike_status.json", status=500)
    mock_feed(aioclient_mock, "v2")
    gare = {CONF_LATITUDE: 48.84, CONF_LONGITUDE: 2.37, CONF_RADIUS: 500}
    await _setup(hass, V2_URL, "old_bikes", [_area("Near Gare", gare, "gare")])
    state = hass.states.get("sensor.near_gare_vehicles_available")
    assert state.state == STATE_UNAVAILABLE


async def test_area_counts_vehicles_of_unpublished_types(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test vehicles without a published type count in total, not in a group.

    The untyped vehicle breaks the spec on purpose: the library tolerates it.
    """

    def add_vehicles(document: dict[str, Any]) -> None:
        base = {"lat": 40.7, "lon": -74.0, "is_reserved": False, "is_disabled": False}
        document["data"]["vehicles"] += [
            {**base, "vehicle_id": "ghost", "vehicle_type_id": "ghost"},
            {**base, "vehicle_id": "untyped"},
        ]

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": add_vehicles}, "v3_dockless"
    )
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Near home", HOME_AREA, "40.70000,-74.00000,500")],
    )
    assert hass.states.get("sensor.near_home_vehicles_available").state == "5"
    assert hass.states.get("sensor.near_home_scooters").state == "2"
    assert hass.states.get("sensor.near_home_e_bikes").state == "1"


async def test_area_counts_vehicles_while_available(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle counts until its availability ends, as of each poll.

    One whose end of availability is unreadable isn't counted: it may be past.
    """
    freezer.move_to("2026-11-05T12:00:00Z")

    def add_vehicles(document: dict[str, Any]) -> None:
        base = {"lat": 40.7, "lon": -74.0, "is_reserved": False, "is_disabled": False}
        document["data"]["vehicles"] += [
            {**base, "vehicle_id": "ending", "available_until": "2026-11-05T12:00:30Z"},
            {**base, "vehicle_id": "ended", "available_until": "2026-11-05T11:00:00Z"},
            {**base, "vehicle_id": "unreadable", "available_until": "soon"},
        ]

    await serve_edited_feed(
        hass, aioclient_mock, {"vehicle_status": add_vehicles}, "v3_dockless"
    )
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Near home", HOME_AREA, "40.70000,-74.00000,500")],
    )
    count = "sensor.near_home_vehicles_available"
    # The fixture's 3, and the vehicle available for another 30 seconds.
    assert hass.states.get(count).state == "4"

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(count).state == "3"


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_area_ignores_zone_occupancy(hass: HomeAssistant) -> None:
    """Test a zone's occupants and size don't re-scan an area following it.

    Moving the zone does.
    """
    attributes = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ZoneEntityStateAttribute.RADIUS: 500,
    }
    hass.states.async_set("zone.work", "0", attributes)
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Work", WORK_AREA, "zone.work,500")],
    )
    count = "sensor.work_vehicles_available"
    with patch(
        "custom_components.mobility_data.gbfs.area.vehicles_in", wraps=vehicles_in
    ) as scan:
        occupied = {
            **attributes,
            ZoneEntityStateAttribute.PERSONS: ["person.alice"],
            ZoneEntityStateAttribute.DEVICE_TRACKERS: ["device_tracker.phone"],
        }
        hass.states.async_set("zone.work", "1", occupied)
        await hass.async_block_till_done()
        assert scan.call_count == 0
        assert hass.states.get(count).state == "3"

        resized = {**occupied, ZoneEntityStateAttribute.RADIUS: 150}
        hass.states.async_set("zone.work", "1", resized)
        await hass.async_block_till_done()
        assert scan.call_count == 0

        hass.states.async_set(
            "zone.work", "1", {**resized, EntityStateAttribute.LATITUDE: 40.72}
        )
        await hass.async_block_till_done()
        # One scan for the area, shared by its sensors.
        assert scan.call_count == 1


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_unknown_subentry_type_creates_no_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a subentry of a type this version doesn't know has no sensors."""
    future = ConfigSubentryDataWithId(
        data={},
        subentry_id="future_1",
        subentry_type="future",
        title="Future",
        unique_id="future",
    )
    entry = await _setup(hass, DOCKLESS_URL, "example_scooters", [future])
    assert not er.async_entries_for_config_entry(entity_registry, entry.entry_id)


ALEX = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ATTR_FRIENDLY_NAME: "Alex",
}
DOCKLESS_VEHICLES_URL = f"{BASE_URL}/v3_dockless/vehicle_status.json"


async def _setup_alex_area(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set("person.alex", "not_home", ALEX)
    return await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [
            _area(
                "Alex (500 m)",
                {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500},
                "person.alex,500",
            )
        ],
    )


async def test_area_follows_its_tracker(
    hass: HomeAssistant, mock_dockless_feed: AiohttpClientMocker
) -> None:
    """Test a tracker area re-counts as the tracker moves or loses its position."""

    def vehicle_calls() -> int:
        return sum(
            str(call[1]) == DOCKLESS_VEHICLES_URL
            for call in mock_dockless_feed.mock_calls
        )

    await _setup_alex_area(hass)
    count = "sensor.alex_500_m_vehicles_available"
    nearest = "sensor.alex_500_m_nearest_vehicle"
    assert hass.states.get(count).state == "3"
    fetched = vehicle_calls()
    assert fetched > 0

    hass.states.async_set(
        "person.alex", "not_home", {**ALEX, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(0.0, abs=0.1)
    # Moving re-counts the vehicles already fetched.
    assert vehicle_calls() == fetched

    # A person away without GPS has no position.
    hass.states.async_set("person.alex", "not_home", {ATTR_FRIENDLY_NAME: "Alex"})
    await hass.async_block_till_done()
    assert hass.states.get(count).state == STATE_UNAVAILABLE

    hass.states.async_set("person.alex", "not_home", ALEX)
    await hass.async_block_till_done()
    assert hass.states.get(count).state == "3"


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_tracker_area_at_home_by_scanner(hass: HomeAssistant) -> None:
    """Test a person seen home by a scanner is placed at home's center."""
    hass.states.async_set(
        "zone.home",
        "1",
        {
            EntityStateAttribute.LATITUDE: 40.72,
            EntityStateAttribute.LONGITUDE: -74.0,
            ZoneEntityStateAttribute.RADIUS: 100,
        },
    )
    await _setup_alex_area(hass)
    nearest = "sensor.alex_500_m_nearest_vehicle"
    assert float(hass.states.get(nearest).state) == pytest.approx(111.2, abs=0.1)

    # A connection tracker reports the zone it's in, not coordinates.
    hass.states.async_set(
        "person.alex",
        "home",
        {
            ATTR_FRIENDLY_NAME: "Alex",
            DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
        },
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(0.0, abs=0.1)


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_tracker_area_follows_its_new_tracker(hass: HomeAssistant) -> None:
    """Test a reconfigured tracker area stops following its old tracker."""
    hass.states.async_set(
        "device_tracker.phone", "not_home", {**ALEX, ATTR_FRIENDLY_NAME: "Phone"}
    )
    entry = await _setup_alex_area(hass)
    nearest = "sensor.alex_500_m_nearest_vehicle"
    result = await entry.start_subentry_reconfigure_flow(hass, "area_1")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500}
    )
    assert result["step_id"] == "map"
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_SHOW_ON_MAP: False}
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(111.2, abs=0.1)

    hass.states.async_set(
        "person.alex", "not_home", {**ALEX, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(111.2, abs=0.1)

    hass.states.async_set(
        "device_tracker.phone",
        "not_home",
        {**ALEX, ATTR_FRIENDLY_NAME: "Phone", EntityStateAttribute.LATITUDE: 40.72},
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(0.0, abs=0.1)


def _set_zone(hass: HomeAssistant, zone_id: str, latitude: float) -> None:
    hass.states.async_set(
        zone_id,
        "0",
        {
            EntityStateAttribute.LATITUDE: latitude,
            EntityStateAttribute.LONGITUDE: -74.0,
            ZoneEntityStateAttribute.RADIUS: 100,
        },
    )


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_tracker_area_follows_the_zone_it_is_placed_in(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a scanner's area moves with its zone while the scanner stays put."""
    _set_zone(hass, "zone.home", 40.7)
    _set_zone(hass, "zone.work", 40.72)
    _set_zone(hass, "zone.school", 41.0)
    hass.states.async_set(
        "device_tracker.phone",
        "home",
        {
            ATTR_FRIENDLY_NAME: "Phone",
            DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home", "zone.work"],
        },
    )
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [
            _area(
                "Phone (500 m)",
                {CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500},
                "device_tracker.phone,500",
            )
        ],
    )
    nearest = "sensor.phone_500_m_nearest_vehicle"
    assert float(hass.states.get(nearest).state) == pytest.approx(111.2, abs=0.1)

    # Another zone, or people entering the scanner's zone, don't touch the area.
    reported = hass.states.get(nearest).last_reported
    freezer.tick(timedelta(seconds=1))
    with patch(
        "custom_components.mobility_data.gbfs.area.vehicles_in", wraps=vehicles_in
    ) as scan:
        _set_zone(hass, "zone.school", 41.1)
        hass.states.async_set(
            "zone.home",
            "2",
            {
                **hass.states.get("zone.home").attributes,
                ZoneEntityStateAttribute.PERSONS: ["person.alex", "person.sam"],
            },
        )
        await hass.async_block_till_done()
    assert scan.call_count == 0
    assert hass.states.get(nearest).last_reported == reported

    _set_zone(hass, "zone.home", 40.72)
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(0.0, abs=0.1)

    # Without its first zone, the scanner is placed at the next one it lists.
    _set_zone(hass, "zone.work", 40.7)
    hass.states.async_remove("zone.home")
    await hass.async_block_till_done()
    assert float(hass.states.get(nearest).state) == pytest.approx(111.2, abs=0.1)

    hass.states.async_remove("zone.work")
    await hass.async_block_till_done()
    assert hass.states.get(nearest).state == STATE_UNAVAILABLE


def _without_sc1(document: dict[str, Any]) -> None:
    document["data"]["vehicles"] = [
        vehicle
        for vehicle in document["data"]["vehicles"]
        if vehicle["vehicle_id"] != "sc1"
    ]


async def test_area_sensor_update_polls_the_system(
    hass: HomeAssistant, mock_dockless_feed: AiohttpClientMocker
) -> None:
    """Test updating an area sensor fetches the vehicles again and re-counts."""
    assert await async_setup_component(hass, "homeassistant", {})
    await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Near home", HOME_AREA, "40.70000,-74.00000,500")],
    )
    count = "sensor.near_home_vehicles_available"
    nearest = "sensor.near_home_nearest_vehicle"
    assert hass.states.get(count).state == "3"
    await serve_edited_feed(
        hass, mock_dockless_feed, {"vehicle_status": _without_sc1}, "v3_dockless"
    )

    await hass.services.async_call(
        "homeassistant", "update_entity", {ATTR_ENTITY_ID: count}, blocking=True
    )
    await hass.async_block_till_done()

    assert [str(call[1]) for call in mock_dockless_feed.mock_calls].count(
        DOCKLESS_VEHICLES_URL
    ) == 1
    assert hass.states.get(count).state == "2"
    assert float(hass.states.get(nearest).state) == pytest.approx(333.6, abs=0.1)


async def test_nearest_vehicle_matches_the_closest_tracker(
    hass: HomeAssistant, mock_dockless_feed: AiohttpClientMocker
) -> None:
    """Test "Nearest vehicle" is the closest tracker's distance.

    At setup, after the area moves and after a later poll.
    """
    work = {
        EntityStateAttribute.LATITUDE: 40.7,
        EntityStateAttribute.LONGITUDE: -74.0,
        ZoneEntityStateAttribute.RADIUS: 500,
        ATTR_FRIENDLY_NAME: "Work",
    }
    hass.states.async_set("zone.work", "0", work)
    entry = await _setup(
        hass,
        DOCKLESS_URL,
        "example_scooters",
        [_area("Work", WORK_AREA, "zone.work,500")],
    )

    def nearest_and_closest() -> tuple[float, float]:
        nearest = float(hass.states.get("sensor.work_nearest_vehicle").state)
        closest = hass.states.get("device_tracker.work_closest_vehicle")
        return nearest, closest.attributes["distance"]

    assert nearest_and_closest() == (111.2, 111.2)
    hass.states.async_set(
        "zone.work", "0", {**work, EntityStateAttribute.LATITUDE: 40.7025}
    )
    await hass.async_block_till_done()
    nearest, closest = nearest_and_closest()
    assert nearest == closest
    assert nearest != 111.2

    # The nearest there, sc2 (55.6 m), is rented: sc1 is next.
    def rent_sc2(document: dict[str, Any]) -> None:
        for vehicle in document["data"]["vehicles"]:
            if vehicle["vehicle_id"] == "sc2":
                vehicle["is_reserved"] = True

    await serve_edited_feed(
        hass, mock_dockless_feed, {"vehicle_status": rent_sc2}, "v3_dockless"
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert nearest_and_closest() == (166.8, 166.8)
