"""Base entity of GBFS areas."""

from typing import override

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from custom_components.mobility_data.const import DOMAIN

from .area import AreaVehicles


class GbfsAreaEntity(Entity):
    """An entity of one area, written after each ranking of its vehicles."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, area: AreaVehicles, description: EntityDescription) -> None:
        """Initialize the entity on the area's device."""
        self.entity_description = description
        self._area = area
        entry = area.entry
        system = entry.runtime_data.system
        # The subentry ID, not its unique ID: moving an area changes the latter.
        area_id = f"{entry.unique_id}_area_{area.subentry.subentry_id}"
        self._attr_unique_id = f"{area_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, area_id)},
            name=area.subentry.title,
            manufacturer=system.operator or system.name,
            entry_type=DeviceEntryType.SERVICE,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Write the state after each ranking.

        The first entity of the area to listen ranks it, so the state the
        platform writes next is current.
        """
        await super().async_added_to_hass()
        self.async_on_remove(self._area.async_add_listener(self.async_write_ha_state))

    async def async_update(self) -> None:
        """Poll the system now; its ranking writes the state.

        Only used by the generic entity update service.
        """
        # Ignore manual update requests if the entity is disabled.
        if not self.enabled:
            return
        await self._area.entry.runtime_data.async_request_refresh()

    @property
    @override
    def available(self) -> bool:
        """Return if vehicles were fetched and the area is placed."""
        return self._area.available
