"""Tests for migrating zone areas to areas following the zone with a radius."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_RADIUS,
    CONF_URL,
    CONF_ZONE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data import _async_migrate_zone_circles
from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    DEFAULT_AREA_RADIUS,
    SUBENTRY_TYPE_AREA,
)

from . import DOCKLESS_URL, HOME_AREA

pytestmark = pytest.mark.usefixtures("mock_dockless_feed")

WORK = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ZoneEntityStateAttribute.RADIUS: 200,
}
COUNT = "sensor.work_vehicles_available"
NEAREST = "sensor.work_nearest_vehicle"


def _area(
    subentry_id: str, title: str, data: dict[str, Any], unique_id: str
) -> ConfigSubentryDataWithId:
    return ConfigSubentryDataWithId(
        data=data,
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_AREA,
        title=title,
        unique_id=unique_id,
    )


def _entry(*areas: ConfigSubentryDataWithId, version: int = 1) -> MockConfigEntry:
    """Return the dockless system as saved before minor version 2: with zone areas."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL},
        version=version,
        minor_version=1,
        subentries_data=list(areas),
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _zone_area(show_on_map: bool = True) -> ConfigSubentryDataWithId:
    return _area(
        "area_work",
        "Work",
        {CONF_ZONE: "zone.work", CONF_SHOW_ON_MAP: show_on_map},
        "zone.work",
    )


async def test_zone_area_follows_the_zone_with_its_radius(
    hass: HomeAssistant,
) -> None:
    """Test a zone area follows the zone, with the zone's radius now.

    Its title and other data stay; its unique ID is a tracker circle's. It
    moves with the zone, and keeps its radius when the zone is resized.
    """
    hass.states.async_set("zone.work", "0", WORK)
    entry = _entry(_zone_area())
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (1, 2)
    subentry = entry.subentries["area_work"]
    assert subentry.title == "Work"
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "zone.work",
        CONF_RADIUS: 200,
        CONF_SHOW_ON_MAP: True,
    }
    assert subentry.unique_id == "zone.work,200"
    assert hass.states.get(COUNT).state == "1"

    hass.states.async_set(
        "zone.work", "0", {**WORK, ZoneEntityStateAttribute.RADIUS: 500}
    )
    await hass.async_block_till_done()
    assert hass.states.get(COUNT).state == "1"

    hass.states.async_set(
        "zone.work", "0", {**WORK, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(NEAREST).state) == pytest.approx(0.0, abs=0.1)


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="zone_gone"),
        pytest.param({**WORK, ZoneEntityStateAttribute.RADIUS: 0}, id="zero_radius"),
        pytest.param(
            {**WORK, ZoneEntityStateAttribute.RADIUS: "wide"}, id="unreadable_radius"
        ),
    ],
)
async def test_zone_without_a_radius_gives_the_default(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a zone area whose zone is gone, or has no radius, gets the default one."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    entry = _entry(_zone_area())
    await _setup(hass, entry)
    subentry = entry.subentries["area_work"]
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "zone.work",
        CONF_RADIUS: DEFAULT_AREA_RADIUS,
        CONF_SHOW_ON_MAP: True,
    }
    assert subentry.unique_id == f"zone.work,{DEFAULT_AREA_RADIUS}"


async def test_zone_gone_leaves_the_area_unavailable_until_it_returns(
    hass: HomeAssistant,
) -> None:
    """Test a zone area whose zone is gone is unavailable, as for any tracker.

    It is placed again once the zone is back.
    """
    entry = _entry(_zone_area())
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert hass.states.get(COUNT).state == STATE_UNAVAILABLE

    hass.states.async_set("zone.work", "0", WORK)
    await hass.async_block_till_done()
    assert hass.states.get(COUNT).state == "3"


async def test_migration_runs_once(hass: HomeAssistant) -> None:
    """Test zone circles are migrated at the first setup, not after a reload."""
    hass.states.async_set("zone.work", "0", WORK)
    entry = _entry(_zone_area())
    with patch(
        "custom_components.mobility_data._async_migrate_zone_circles",
        wraps=_async_migrate_zone_circles,
    ) as migrate:
        await _setup(hass, entry)
        migrate.assert_called_once()
        migrate.reset_mock()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        migrate.assert_not_called()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2


async def test_migrated_unique_id_taken_keeps_the_old_one(
    hass: HomeAssistant,
) -> None:
    """Test a zone area whose new unique ID another area has keeps its own.

    Home Assistant refuses a second subentry with a unique ID; the data
    still follows the zone.
    """
    hass.states.async_set("zone.work", "0", WORK)
    entry = _entry(
        _area(
            "area_home", "Home", {**HOME_AREA, CONF_SHOW_ON_MAP: False}, "zone.work,200"
        ),
        _zone_area(show_on_map=False),
    )
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    subentry = entry.subentries["area_work"]
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "zone.work",
        CONF_RADIUS: 200,
        CONF_SHOW_ON_MAP: False,
    }
    assert subentry.unique_id == "zone.work"
    assert entry.subentries["area_home"].unique_id == "zone.work,200"


async def test_zone_data_of_another_type_is_left_alone(hass: HomeAssistant) -> None:
    """Test only areas and on-demand service are migrated: they alone had zones."""
    hass.states.async_set("zone.work", "0", WORK)
    future = ConfigSubentryDataWithId(
        data={CONF_ZONE: "zone.work"},
        subentry_id="future_1",
        subentry_type="future",
        title="Future",
        unique_id="zone.work",
    )
    entry = _entry(future)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    subentry = entry.subentries["future_1"]
    assert dict(subentry.data) == {CONF_ZONE: "zone.work"}
    assert subentry.unique_id == "zone.work"


async def test_entry_without_zone_areas_is_only_bumped(hass: HomeAssistant) -> None:
    """Test an entry without zone areas keeps its subentries as they are."""
    data = {**HOME_AREA, CONF_SHOW_ON_MAP: False}
    entry = _entry(_area("area_home", "Home", data, "home"))
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    subentry = entry.subentries["area_home"]
    assert dict(subentry.data) == data
    assert subentry.unique_id == "home"
    assert subentry.title == "Home"


async def test_entry_from_a_newer_version_is_not_set_up(hass: HomeAssistant) -> None:
    """Test an entry saved by a newer major version is neither migrated nor set up."""
    entry = _entry(_zone_area(), version=2)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert dict(entry.subentries["area_work"].data) == {
        CONF_ZONE: "zone.work",
        CONF_SHOW_ON_MAP: True,
    }
