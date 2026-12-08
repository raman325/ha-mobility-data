"""Base entity of a GTFS subentry."""

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.mobility_data.const import DOMAIN

from .coordinator import GtfsRealtimeCoordinator


class GtfsSubentryEntity(CoordinatorEntity[GtfsRealtimeCoordinator]):
    """An entity of a board, a trip or on-demand service, on its own device."""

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
