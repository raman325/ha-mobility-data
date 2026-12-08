"""Binary sensors of a GTFS feed."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import SUBENTRY_TYPE_ON_DEMAND
from .coordinator import GtfsConfigEntry, subentries_of_type
from .entity import GtfsOnDemandEntity

AVAILABLE_NOW = BinarySensorEntityDescription(
    key="available_now", translation_key="available_now"
)


@callback
def async_setup_binary_sensors(
    entry: GtfsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add each on-demand service's binary sensor once the feed was first polled."""
    coordinator = entry.runtime_data.realtime

    @callback
    def add_entities() -> None:
        for subentry in subentries_of_type(entry, SUBENTRY_TYPE_ON_DEMAND):
            async_add_entities(
                [GtfsAvailableNowBinarySensor(coordinator, subentry, AVAILABLE_NOW)],
                config_subentry_id=subentry.subentry_id,
            )

    coordinator.async_when_ready(add_entities)


class GtfsAvailableNowBinarySensor(GtfsOnDemandEntity, BinarySensorEntity):
    """Whether a window of on-demand service picking up is open.

    Only windows a rider can be picked up in are read, again as one opens
    or closes.
    """

    @property
    @override
    def is_on(self) -> bool:
        """Return if the first window has opened."""
        windows = self._read.windows
        return bool(windows) and windows[0].window_start <= dt_util.utcnow()
