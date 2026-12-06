"""Circles a subentry covers: a zone or tracker it follows, or a spot on the map."""

from collections.abc import Mapping
from enum import StrEnum
import math
from typing import Any

from aiomobilitydatabase.feeds import Circle
import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ENTITY_ID_HOME,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_ZONE,
    STATE_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)

ZONE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ZONE): EntitySelector(
            EntitySelectorConfig(domain=ZONE_DOMAIN)
        )
    }
)

LOCATION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): TextSelector(),
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
    }
)

TRACKER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ENTITY_ID): EntitySelector(
            EntitySelectorConfig(domain=[PERSON_DOMAIN, DEVICE_TRACKER_DOMAIN])
        ),
        probatio.Required(CONF_RADIUS): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=100000,
                step=1,
                unit_of_measurement=UnitOfLength.METERS,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
)


class CircleKind(StrEnum):
    """How a subentry places its circle."""

    ZONE = "zone"
    TRACKER = "tracker"
    LOCATION = "location"


def circle_kind(subentry: ConfigSubentry) -> CircleKind:
    """Return how a subentry places its circle, from the keys its data has.

    A zone circle stores the zone, a tracker circle the tracker and its
    radius, and a map circle its center and radius.
    """
    data = subentry.data
    if CONF_ZONE in data:
        return CircleKind.ZONE
    if CONF_ENTITY_ID in data:
        return CircleKind.TRACKER
    return CircleKind.LOCATION


def subentry_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the subentry's circle now.

    None when its zone or tracker is gone or has no position, or when the
    radius isn't positive.
    """
    data = subentry.data
    circle: Circle | None
    match circle_kind(subentry):
        case CircleKind.ZONE:
            circle = _zone_circle(hass, data[CONF_ZONE])
        case CircleKind.TRACKER:
            circle = _tracker_circle(hass, data[CONF_ENTITY_ID], data[CONF_RADIUS])
        case CircleKind.LOCATION:
            circle = Circle(
                latitude=data[CONF_LATITUDE],
                longitude=data[CONF_LONGITUDE],
                radius_m=data[CONF_RADIUS],
            )
    return circle if circle is not None and circle.radius_m > 0 else None


def followed_entity_id(subentry: ConfigSubentry) -> str | None:
    """Return the zone or tracker whose state moves the subentry's circle."""
    match circle_kind(subentry):
        case CircleKind.ZONE:
            zone_id: str = subentry.data[CONF_ZONE]
            return zone_id
        case CircleKind.TRACKER:
            entity_id: str = subentry.data[CONF_ENTITY_ID]
            return entity_id
        case CircleKind.LOCATION:
            return None


def _position(state: State) -> tuple[float, float] | None:
    """Return a state's latitude and longitude, or None without both."""
    try:
        return (
            float(state.attributes[EntityStateAttribute.LATITUDE]),
            float(state.attributes[EntityStateAttribute.LONGITUDE]),
        )
    except KeyError, TypeError, ValueError:
        return None


def _zone_circle(hass: HomeAssistant, zone_id: str) -> Circle | None:
    """Return a zone's circle, or None when it's gone or incomplete."""
    if (state := hass.states.get(zone_id)) is None or (
        position := _position(state)
    ) is None:
        return None
    try:
        radius = float(state.attributes[ZoneEntityStateAttribute.RADIUS])
    except KeyError, TypeError, ValueError:
        return None
    return Circle(latitude=position[0], longitude=position[1], radius_m=radius)


def _tracker_circle(
    hass: HomeAssistant, entity_id: str, radius: float
) -> Circle | None:
    """Return the radius around a tracker, or None when it can't be placed.

    A tracker without coordinates, such as a router or Bluetooth scanner, or a
    person whose source is one, still lists the zones it is in. It is placed at
    the center of the first of them that exists and has coordinates: Home
    Assistant lists a scanner's own zone first, and otherwise the smallest
    zone first. A legacy scanner at home lists no zones and counts as in the
    home zone, as it does for Home Assistant's person entity.
    """
    if (state := hass.states.get(entity_id)) is None or state.state in (
        STATE_UNKNOWN,
        STATE_UNAVAILABLE,
    ):
        return None
    if (position := _position(state)) is None:
        zone_ids = state.attributes.get(DeviceTrackerEntityStateAttribute.IN_ZONES)
        if zone_ids is None and state.state == STATE_HOME:
            zone_ids = [ENTITY_ID_HOME]
        if not isinstance(zone_ids, list):
            return None
        position = next(
            (
                zone_position
                for zone_id in zone_ids
                if isinstance(zone_id, str)
                and (zone := hass.states.get(zone_id)) is not None
                and (zone_position := _position(zone)) is not None
            ),
            None,
        )
        if position is None:
            return None
    return Circle(latitude=position[0], longitude=position[1], radius_m=radius)


def tracker_unique_id(data: Mapping[str, Any]) -> str:
    """Identify a tracker area by its tracker and rounded radius."""
    return f"{data[CONF_ENTITY_ID]},{round(data[CONF_RADIUS])}"


def location_data(
    location: Mapping[str, float], default_radius: float
) -> dict[str, float]:
    """Return the data of a circle picked with the location selector.

    The selector leaves the radius out when it wasn't touched.
    """
    return {
        CONF_LATITUDE: location[CONF_LATITUDE],
        CONF_LONGITUDE: location[CONF_LONGITUDE],
        CONF_RADIUS: location.get(CONF_RADIUS, default_radius),
    }


def location_unique_id(data: Mapping[str, float]) -> str:
    """Identify a map-picked circle by its rounded center and radius."""
    return (
        f"{data[CONF_LATITUDE]:.5f},{data[CONF_LONGITUDE]:.5f},"
        f"{round(data[CONF_RADIUS])}"
    )


def radius_is_valid(radius: float) -> bool:
    """Return whether a radius is a finite number above 0."""
    return math.isfinite(radius) and radius > 0
