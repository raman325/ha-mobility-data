"""Circles a subentry covers: a zone or tracker it follows, or a spot on the map."""

from collections.abc import Mapping
import math
from typing import Any

from aiomobilitydatabase.feeds import Circle
import probatio

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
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
    EntityStateAttribute,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant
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


def subentry_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the subentry's circle now.

    None when its zone or tracker is gone or has no position, or when the
    radius isn't positive.
    """
    data = subentry.data
    if (zone_id := data.get(CONF_ZONE)) is not None:
        circle = _entity_circle(hass, zone_id, None)
    elif (entity_id := data.get(CONF_ENTITY_ID)) is not None:
        circle = _entity_circle(hass, entity_id, data[CONF_RADIUS])
    else:
        circle = Circle(
            latitude=data[CONF_LATITUDE],
            longitude=data[CONF_LONGITUDE],
            radius_m=data[CONF_RADIUS],
        )
    return circle if circle is not None and circle.radius_m > 0 else None


def _entity_circle(
    hass: HomeAssistant, entity_id: str, radius: float | None
) -> Circle | None:
    """Return the circle around an entity's position, or None without one.

    A zone brings its own radius (``radius`` None); a tracker's is given.
    """
    if (state := hass.states.get(entity_id)) is None:
        return None
    attributes = state.attributes
    try:
        return Circle(
            latitude=float(attributes[EntityStateAttribute.LATITUDE]),
            longitude=float(attributes[EntityStateAttribute.LONGITUDE]),
            radius_m=float(
                attributes[ZoneEntityStateAttribute.RADIUS]
                if radius is None
                else radius
            ),
        )
    except KeyError, TypeError, ValueError:
        return None


def followed_entity_id(subentry: ConfigSubentry) -> str | None:
    """Return the zone or tracker whose state moves the subentry's circle."""
    entity_id: str | None = subentry.data.get(CONF_ZONE) or subentry.data.get(
        CONF_ENTITY_ID
    )
    return entity_id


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
