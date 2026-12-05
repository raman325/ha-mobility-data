"""Tests for the zone-or-map circle helpers."""

from types import MappingProxyType
from typing import Any

from aiomobilitydatabase.feeds import Circle
import pytest

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import SUBENTRY_TYPE_AREA
from custom_components.mobility_data.zones import (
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
        hass.states.async_set("device_tracker.phone", "home", attributes)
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
