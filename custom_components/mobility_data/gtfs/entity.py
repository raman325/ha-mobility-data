"""Base entities of a GTFS subentry."""

from enum import Enum
from typing import override

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.mobility_data.const import DOMAIN

from .coordinator import GtfsRealtimeCoordinator, OnDemandRead


def vocabulary(value: Enum | None) -> str | None:
    """Return a GTFS vocabulary value as a state attribute: its name, lowercase."""
    return value.name.lower() if value is not None else None


class GtfsFeedEntity(CoordinatorEntity[GtfsRealtimeCoordinator]):
    """An entity of the whole feed, on the feed's device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: GtfsRealtimeCoordinator, description: EntityDescription
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.unique_id}")},
            name=entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )


class GtfsSubentryEntity(CoordinatorEntity[GtfsRealtimeCoordinator]):
    """An entity of a board, a trip or on-demand service, on its own device.

    Unavailable while a board's or trip's stops are gone from the schedule.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GtfsRealtimeCoordinator,
        subentry: ConfigSubentry,
        description: EntityDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._subentry = subentry
        # The subentry ID, not its unique ID: reconfiguring changes the latter.
        device_id = f"{coordinator.config_entry.unique_id}_{subentry.subentry_id}"
        self._attr_unique_id = f"{device_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=subentry.title,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the departures were read and the stops are in the schedule."""
        return (
            super().available
            and self._subentry.subentry_id not in self.coordinator.static.missing
        )


class GtfsOnDemandEntity(GtfsSubentryEntity):
    """An entity of on-demand service, unavailable while its circle is unknown."""

    @property
    def _read(self) -> OnDemandRead:
        """Return the service's windows, as last read."""
        return self.coordinator.data.on_demand[self._subentry.subentry_id]

    @property
    @override
    def available(self) -> bool:
        """Return if the windows were read in the service's circle."""
        return super().available and self._read.circle is not None
