"""Device trackers of GBFS areas: their closest vehicles."""

from typing import Any, override

from aiomobilitydatabase.feeds import GbfsVehicle

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    TrackerEntity,
    TrackerEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.unit_conversion import DistanceConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mobility_data.const import DOMAIN

from .area import AreaVehicles
from .coordinator import GbfsConfigEntry
from .entity import GbfsAreaEntity
from .sensor import VEHICLE_GROUP_KEYS, vehicle_group

# Slot 1, 2 and 3: the closest, second and third closest vehicle.
CLOSEST_VEHICLES = (
    TrackerEntityDescription(
        key="closest_vehicle_1", translation_key="closest_vehicle"
    ),
    TrackerEntityDescription(
        key="closest_vehicle_2",
        translation_key="second_closest_vehicle",
        entity_registry_enabled_default=False,
    ),
    TrackerEntityDescription(
        key="closest_vehicle_3",
        translation_key="third_closest_vehicle",
        entity_registry_enabled_default=False,
    ),
)

CLOSEST_VEHICLE_KEYS = frozenset(
    description.translation_key for description in CLOSEST_VEHICLES
)


@callback
def async_closest_vehicle_trackers(hass: HomeAssistant) -> list[str]:
    """Return the closest-vehicle trackers of every area, disabled ones too."""
    return sorted(
        entity.entity_id
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN
        and entity.domain == DEVICE_TRACKER_DOMAIN
        and entity.translation_key in CLOSEST_VEHICLE_KEYS
    )


@callback
def async_setup_device_trackers(
    entry: GbfsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add each area's closest-vehicle trackers."""
    for subentry_id, area in entry.runtime_data.areas.items():
        async_add_entities(
            (
                GbfsClosestVehicleTracker(area, slot, description)
                for slot, description in enumerate(CLOSEST_VEHICLES, start=1)
            ),
            config_subentry_id=subentry_id,
        )


class GbfsClosestVehicleTracker(GbfsAreaEntity, TrackerEntity):
    """The vehicle at one rank of an area's ranking.

    A slot follows a rank, not a vehicle: when the closest is rented, the
    next moves up. Unavailable while the area has fewer vehicles.
    """

    entity_description: TrackerEntityDescription
    # Deep links can be long, and they're only useful now.
    _unrecorded_attributes = frozenset({"rental_uris"})

    def __init__(
        self, area: AreaVehicles, slot: int, description: TrackerEntityDescription
    ) -> None:
        """Initialize the tracker of the slot (1 is the closest)."""
        super().__init__(area, description)
        self._index = slot - 1

    @property
    def _slot(self) -> tuple[GbfsVehicle, float] | None:
        """Return the slot's vehicle and its distance in meters, if any."""
        ranked = self._area.ranked
        return ranked[self._index] if self._index < len(ranked) else None

    def _length(self, meters: float) -> float:
        """Return a length in the unit system's: meters, or feet on US customary."""
        length = (
            DistanceConverter.convert(meters, UnitOfLength.METERS, UnitOfLength.FEET)
            if self.hass.config.units is US_CUSTOMARY_SYSTEM
            else meters
        )
        # One decimal in either unit: positions are accurate to meters at best.
        return round(length, 1)

    @property
    @override
    def available(self) -> bool:
        """Return if the area has a vehicle at this rank."""
        return super().available and self._slot is not None

    @property
    @override
    def latitude(self) -> float | None:
        """Return the vehicle's latitude."""
        return None if (slot := self._slot) is None else slot[0].latitude

    @property
    @override
    def longitude(self) -> float | None:
        """Return the vehicle's longitude."""
        return None if (slot := self._slot) is None else slot[0].longitude

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the vehicle's distance, type, group, range, fuel and rental links.

        The distance, from the area's center, is always shown; the rest are
        left out when the system publishes nothing for them. The type is the
        system's own name for it, so it's left out rather than made up when
        there's none. The group is a fixed key the frontend translates.
        """
        if (slot := self._slot) is None:
            return None
        vehicle, distance_m = slot
        attributes: dict[str, Any] = {}
        vehicle_type = (
            None
            if vehicle.vehicle_type_id is None
            else self._area.vehicle_types.get(vehicle.vehicle_type_id)
        )
        if vehicle_type is not None:
            # A blank name is no name.
            if vehicle_type.name and (name := vehicle_type.name.strip()):
                attributes["vehicle_type"] = name
            if (group := vehicle_group(vehicle_type)) is not None:
                attributes["vehicle_group"] = VEHICLE_GROUP_KEYS[group]
        attributes["distance"] = self._length(distance_m)
        if vehicle.current_range_m is not None:
            attributes["current_range"] = self._length(vehicle.current_range_m)
        if vehicle.current_fuel_percent is not None:
            attributes["current_fuel_percent"] = vehicle.current_fuel_percent
        if vehicle.rental_uris:
            attributes["rental_uris"] = dict(vehicle.rental_uris)
        return attributes

    @property
    @override
    def entity_category(self) -> EntityCategory | None:
        """Return None: trackers default to diagnostic, but this is a primary entity of the area."""
        return None

    @property
    @override
    def force_update(self) -> bool:
        """Return False: a vehicle that hasn't moved is no new state."""
        return False
