"""Tests for migrating zone areas to map circles, and areas left unplaced."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
    CONF_ZONE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    SUBENTRY_TYPE_AREA,
)

from . import DOCKLESS_URL, HOME_AREA

pytestmark = pytest.mark.usefixtures("mock_dockless_feed")

WORK = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ZoneEntityStateAttribute.RADIUS: 500,
}
# The map circle a zone area at work becomes.
WORK_CIRCLE = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500.0}
WORK_CIRCLE_ID = "40.70000,-74.00000,500"
COUNT = "sensor.work_vehicles_available"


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


async def test_zone_area_becomes_a_map_circle(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a zone area becomes a map circle at the zone's center and size.

    Its title and other data stay; its unique ID is a map circle's. It no
    longer follows the zone, and raises no issue.
    """
    hass.states.async_set("zone.work", "0", WORK)
    entry = _entry(_zone_area())
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (1, 2)
    subentry = entry.subentries["area_work"]
    assert subentry.title == "Work"
    assert dict(subentry.data) == {**WORK_CIRCLE, CONF_SHOW_ON_MAP: True}
    assert subentry.unique_id == WORK_CIRCLE_ID
    assert hass.states.get(COUNT).state == "3"
    assert not issue_registry.issues

    hass.states.async_set(
        "zone.work", "0", {**WORK, EntityStateAttribute.LATITUDE: 40.72}
    )
    await hass.async_block_till_done()
    assert hass.states.get(COUNT).state == "3"


async def test_migrated_unique_id_taken_keeps_the_old_one(
    hass: HomeAssistant,
) -> None:
    """Test a zone area whose circle another area has keeps its unique ID.

    Home Assistant refuses a second subentry with a unique ID; the data
    still becomes the map circle.
    """
    hass.states.async_set("zone.work", "0", WORK)
    entry = _entry(
        _area(
            "area_home", "Home", {**HOME_AREA, CONF_SHOW_ON_MAP: False}, WORK_CIRCLE_ID
        ),
        _zone_area(show_on_map=False),
    )
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    subentry = entry.subentries["area_work"]
    assert dict(subentry.data) == {**WORK_CIRCLE, CONF_SHOW_ON_MAP: False}
    assert subentry.unique_id == "zone.work"
    assert entry.subentries["area_home"].unique_id == WORK_CIRCLE_ID


async def test_two_zone_areas_at_one_circle(hass: HomeAssistant) -> None:
    """Test of two zone areas becoming the same circle, only the first takes its ID."""
    hass.states.async_set("zone.work", "0", WORK)
    hass.states.async_set("zone.office", "0", WORK)
    entry = _entry(
        _zone_area(),
        _area(
            "area_office",
            "Office",
            {CONF_ZONE: "zone.office", CONF_SHOW_ON_MAP: False},
            "zone.office",
        ),
    )
    await _setup(hass, entry)
    assert entry.subentries["area_work"].unique_id == WORK_CIRCLE_ID
    office = entry.subentries["area_office"]
    assert office.unique_id == "zone.office"
    assert dict(office.data) == {**WORK_CIRCLE, CONF_SHOW_ON_MAP: False}


async def test_zone_gone_leaves_the_area_unplaced(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a zone area whose zone is gone stays as it is, unplaced, with an issue.

    Its entities are unavailable. Migration runs once: the zone coming back
    doesn't place the area.
    """
    entry = _entry(_zone_area())
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    subentry = entry.subentries["area_work"]
    assert dict(subentry.data) == {CONF_ZONE: "zone.work", CONF_SHOW_ON_MAP: True}
    assert subentry.unique_id == "zone.work"
    assert hass.states.get(COUNT).state == STATE_UNAVAILABLE
    issue = issue_registry.async_get_issue(
        DOMAIN, f"zone_circle_{entry.entry_id}_area_work"
    )
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert not issue.is_persistent
    assert issue.translation_key == "zone_circle"
    assert issue.translation_placeholders == {"name": "Work", "zone": "zone.work"}
    assert issue.config_entry_id == entry.entry_id
    assert issue.config_subentry_id == "area_work"

    hass.states.async_set("zone.work", "0", WORK)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert dict(entry.subentries["area_work"].data) == {
        CONF_ZONE: "zone.work",
        CONF_SHOW_ON_MAP: True,
    }
    assert hass.states.get(COUNT).state == STATE_UNAVAILABLE


async def test_unplaced_issue_goes_with_its_subentry(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test removing an unplaced area, or its system, deletes its issue."""
    entry = _entry(
        _zone_area(),
        _area("area_depot", "Depot", {CONF_ZONE: "zone.depot"}, "zone.depot"),
    )
    await _setup(hass, entry)
    work = f"zone_circle_{entry.entry_id}_area_work"
    depot = f"zone_circle_{entry.entry_id}_area_depot"
    assert issue_registry.async_get_issue(DOMAIN, work) is not None
    assert issue_registry.async_get_issue(DOMAIN, depot) is not None

    assert hass.config_entries.async_remove_subentry(entry, "area_work")
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, work) is None
    assert issue_registry.async_get_issue(DOMAIN, depot) is not None

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, depot) is None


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
