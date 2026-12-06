"""Tests for the zone-or-map circle helpers."""

from types import MappingProxyType
from typing import Any

from aiomobilitydatabase.feeds import Circle
import pytest

from homeassistant.components.device_tracker import DeviceTrackerEntityStateAttribute
from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.gbfs.const import SUBENTRY_TYPE_AREA
from custom_components.mobility_data.zones import (
    CircleKind,
    circle_kind,
    followed_entity_id,
    location_data,
    location_unique_id,
    radius_is_valid,
    subentry_circle,
    tracker_unique_id,
)

HOME = Circle(latitude=40.7, longitude=-74.0, radius_m=500)


def _subentry(data: dict[str, Any]) -> ConfigSubentry:
    return ConfigSubentry(
        data=MappingProxyType(data),
        subentry_type=SUBENTRY_TYPE_AREA,
        title="Area",
        unique_id="area",
    )


async def test_location_subentry_circle(hass: HomeAssistant) -> None:
    """Test a location area is the circle it stores."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == HOME


async def test_location_area_without_a_radius(hass: HomeAssistant) -> None:
    """Test a stored circle with no positive radius is no circle."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 0})
    assert subentry_circle(hass, subentry) is None


async def test_zone_subentry_circle(hass: HomeAssistant) -> None:
    """Test a zone area is the zone's current circle."""
    hass.states.async_set(
        "zone.work",
        "0",
        {
            EntityStateAttribute.LATITUDE: 40.7,
            EntityStateAttribute.LONGITUDE: -74.0,
            ZoneEntityStateAttribute.RADIUS: 500,
        },
    )
    assert subentry_circle(hass, _subentry({CONF_ZONE: "zone.work"})) == HOME


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="zone_removed"),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
            },
            id="no_radius",
        ),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
                ZoneEntityStateAttribute.RADIUS: None,
            },
            id="none_radius",
        ),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: 40.7,
                EntityStateAttribute.LONGITUDE: -74.0,
                ZoneEntityStateAttribute.RADIUS: 0,
            },
            id="zero_radius",
        ),
    ],
)
async def test_zone_area_without_a_circle(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a missing or incomplete zone has no circle."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    assert subentry_circle(hass, _subentry({CONF_ZONE: "zone.work"})) is None


def test_location_data_defaults_the_radius() -> None:
    """Test a location without a radius gets the default one."""
    assert location_data({CONF_LATITUDE: 1.0, CONF_LONGITUDE: 2.0}, 750) == {
        CONF_LATITUDE: 1.0,
        CONF_LONGITUDE: 2.0,
        CONF_RADIUS: 750,
    }


def test_location_unique_id_rounds() -> None:
    """Test a map circle is identified by its rounded center and radius."""
    data = {CONF_LATITUDE: 40.7000004, CONF_LONGITUDE: -74.0, CONF_RADIUS: 499.6}
    assert location_unique_id(data) == "40.70000,-74.00000,500"


@pytest.mark.parametrize(
    ("radius", "valid"),
    [
        (1.0, True),
        (0.0, False),
        (-5.0, False),
        (float("nan"), False),
        (float("inf"), False),
    ],
)
def test_radius_is_valid(radius: float, valid: bool) -> None:
    """Test only a finite radius above 0 is valid."""
    assert radius_is_valid(radius) is valid


async def test_tracker_circle(hass: HomeAssistant) -> None:
    """Test a tracker area is the stored radius around the tracker."""
    hass.states.async_set(
        "person.alex",
        "not_home",
        {EntityStateAttribute.LATITUDE: 40.7, EntityStateAttribute.LONGITUDE: -74.0},
    )
    subentry = _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) == HOME


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="tracker_removed"),
        pytest.param({}, id="no_position"),
        pytest.param({EntityStateAttribute.LATITUDE: 40.7}, id="no_longitude"),
        pytest.param(
            {EntityStateAttribute.LATITUDE: None, EntityStateAttribute.LONGITUDE: None},
            id="none_position",
        ),
    ],
)
async def test_tracker_without_a_position(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a missing tracker, or one without a position, has no circle."""
    if attributes is not None:
        hass.states.async_set("device_tracker.phone", "not_home", attributes)
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) is None


def test_followed_entity_id() -> None:
    """Test the zone or tracker whose state moves the circle."""
    assert followed_entity_id(_subentry({CONF_ZONE: "zone.work"})) == "zone.work"
    assert (
        followed_entity_id(
            _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0})
        )
        == "person.alex"
    )
    assert (
        followed_entity_id(
            _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
        )
        is None
    )


def test_tracker_unique_id_rounds() -> None:
    """Test a tracker area is identified by the tracker and its rounded radius."""
    data = {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 499.6}
    assert tracker_unique_id(data) == "person.alex,500"


IN_ZONES = DeviceTrackerEntityStateAttribute.IN_ZONES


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


async def test_scanner_at_home_is_placed_at_home(hass: HomeAssistant) -> None:
    """Test a scanner without coordinates is placed at the zone it's in."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set("device_tracker.phone", "home", {IN_ZONES: ["zone.home"]})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == HOME


async def test_person_on_a_connection_tracker(hass: HomeAssistant) -> None:
    """Test a person whose source is a connection tracker is placed at its zone."""
    _set_zone(hass, "zone.work", 40.72)
    _set_zone(hass, "zone.campus", 40.8)
    hass.states.async_set(
        "person.alex", "Work", {IN_ZONES: ["zone.work", "zone.campus"]}
    )
    subentry = _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 300})
    assert subentry_circle(hass, subentry) == Circle(
        latitude=40.72, longitude=-74.0, radius_m=300
    )


@pytest.mark.parametrize(
    ("in_zones", "expected"),
    [
        pytest.param(
            ["zone.gone", "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="falls_to_next",
        ),
        pytest.param(
            ["zone.empty", "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="skips_zone_without_position",
        ),
        pytest.param(
            [None, "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="skips_malformed_entry",
        ),
        pytest.param(["zone.gone"], None, id="none_left"),
        pytest.param([], None, id="not_home"),
        pytest.param("zone.work", None, id="not_a_list"),
    ],
)
async def test_tracker_placed_at_first_listed_zone(
    hass: HomeAssistant, in_zones: Any, expected: Circle | None
) -> None:
    """Test listed zones that are gone, unplaced or malformed are skipped."""
    _set_zone(hass, "zone.work", 40.72)
    hass.states.async_set("zone.empty", "0", {})
    hass.states.async_set("device_tracker.phone", "home", {IN_ZONES: in_zones})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == expected


@pytest.mark.parametrize("state", [STATE_UNKNOWN, STATE_UNAVAILABLE])
async def test_tracker_unknown_or_unavailable(hass: HomeAssistant, state: str) -> None:
    """Test a tracker that is unknown or unavailable has no circle."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set(
        "device_tracker.phone",
        state,
        {
            EntityStateAttribute.LATITUDE: 40.7,
            EntityStateAttribute.LONGITUDE: -74.0,
            IN_ZONES: ["zone.home"],
        },
    )
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) is None


@pytest.mark.parametrize(
    ("state", "attributes", "placed"),
    [
        pytest.param("home", {}, True, id="legacy_home"),
        pytest.param("not_home", {}, False, id="legacy_away"),
        pytest.param("home", {IN_ZONES: []}, False, id="modern_empty_zones"),
        pytest.param("not_home", {IN_ZONES: []}, False, id="modern_away"),
    ],
)
async def test_legacy_scanner_at_home(
    hass: HomeAssistant, state: str, attributes: dict[str, Any], placed: bool
) -> None:
    """Test a scanner that lists no zones is home only when it says so."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set("device_tracker.old", state, attributes)
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.old", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == (HOME if placed else None)


async def test_legacy_scanner_at_home_without_home_zone(hass: HomeAssistant) -> None:
    """Test a legacy scanner at home has no circle while there is no home zone."""
    hass.states.async_set("device_tracker.old", "home", {})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.old", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) is None


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        pytest.param({CONF_ZONE: "zone.work"}, CircleKind.ZONE, id="zone"),
        pytest.param(
            {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0},
            CircleKind.TRACKER,
            id="tracker",
        ),
        pytest.param(
            {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500},
            CircleKind.LOCATION,
            id="location",
        ),
        pytest.param(
            {CONF_ZONE: "zone.work", "stop_ids": ["S1"]},
            CircleKind.ZONE,
            id="zone_with_more_data",
        ),
    ],
)
def test_circle_kind(data: dict[str, Any], kind: CircleKind) -> None:
    """Test how a subentry places its circle is told by the keys its data has."""
    assert circle_kind(_subentry(data)) is kind
