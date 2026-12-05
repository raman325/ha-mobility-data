"""Circles a subentry covers: a zone it follows, or a spot on the map."""

from collections.abc import Mapping
import math

from aiomobilitydatabase.feeds import Circle
import probatio

from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_ZONE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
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


def subentry_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the subentry's circle now.

    None when its zone is gone or incomplete, or when the radius isn't positive.
    """
    if (zone_id := subentry.data.get(CONF_ZONE)) is None:
        circle = Circle(
            latitude=subentry.data[CONF_LATITUDE],
            longitude=subentry.data[CONF_LONGITUDE],
            radius_m=subentry.data[CONF_RADIUS],
        )
    elif (state := hass.states.get(zone_id)) is None:
        return None
    else:
        try:
            circle = Circle(
                latitude=float(state.attributes[EntityStateAttribute.LATITUDE]),
                longitude=float(state.attributes[EntityStateAttribute.LONGITUDE]),
                radius_m=float(state.attributes[ZoneEntityStateAttribute.RADIUS]),
            )
        except KeyError, TypeError, ValueError:
            return None
    return circle if circle.radius_m > 0 else None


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
