"""Sensors of GBFS stations and areas."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import override

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import (
    GbfsFormFactor,
    GbfsPropulsionType,
    GbfsStation,
    GbfsVehicle,
    GbfsVehicleType,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import UnitOfLength
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import TrackStates, async_track_state_change_filtered
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.zones import (
    CircleKind,
    circle_kind,
    followed_entity_id,
    subentry_circle,
)

from .area import nearest_m, vehicles_in
from .const import CONF_STATION_ID, SUBENTRY_TYPE_AREA, SUBENTRY_TYPE_STATION
from .coordinator import GbfsConfigEntry, GbfsCoordinator

GROUPS = (
    "classic_bikes",
    "e_bikes",
    "cargo_bikes",
    "scooters",
    "mopeds",
    "cars",
    "other_vehicles",
)

_FORM_FACTOR_GROUPS = {
    GbfsFormFactor.CARGO_BICYCLE: "cargo_bikes",
    GbfsFormFactor.SCOOTER_STANDING: "scooters",
    GbfsFormFactor.SCOOTER_SEATED: "scooters",
    # GBFS 2.2; 2.3 split it into standing and seated.
    GbfsFormFactor.SCOOTER: "scooters",
    GbfsFormFactor.MOPED: "mopeds",
    GbfsFormFactor.CAR: "cars",
    GbfsFormFactor.OTHER: "other_vehicles",
}


def vehicle_group(vehicle_type: GbfsVehicleType) -> str | None:
    """Return the sensor group a vehicle type counts towards."""
    if vehicle_type.form_factor is GbfsFormFactor.BICYCLE:
        propulsion = vehicle_type.propulsion_type
        # Human is the only unpowered propulsion type, so one newer than the
        # library (stated but unreadable) is motorized; none stated is not.
        if propulsion is GbfsPropulsionType.HUMAN or (
            propulsion is None
            and "propulsion_type" not in vehicle_type.unreadable_fields
        ):
            return "classic_bikes"
        return "e_bikes"
    if vehicle_type.form_factor is None:
        return None
    return _FORM_FACTOR_GROUPS.get(vehicle_type.form_factor)


@dataclass(frozen=True, kw_only=True)
class GbfsSensorEntityDescription(SensorEntityDescription):
    """Describes a GBFS station sensor."""

    value_fn: Callable[[GbfsStation, Mapping[str, GbfsVehicleType]], int | None]


VEHICLES_AVAILABLE = GbfsSensorEntityDescription(
    key="vehicles_available",
    translation_key="vehicles_available",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda station, _: station.bikes_available,
)

DOCKS_AVAILABLE = GbfsSensorEntityDescription(
    key="docks_available",
    translation_key="docks_available",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda station, _: station.docks_available,
)


def _group_description(group: str) -> GbfsSensorEntityDescription:
    """Describe the sensor counting one group's vehicle types at a station."""

    def value(
        station: GbfsStation, vehicle_types: Mapping[str, GbfsVehicleType]
    ) -> int | None:
        if station.vehicle_types_available is None:
            return None
        return sum(
            count
            for type_id, count in station.vehicle_types_available.items()
            if (vehicle_type := vehicle_types.get(type_id)) is not None
            and vehicle_group(vehicle_type) == group
        )

    return GbfsSensorEntityDescription(
        key=group,
        translation_key=group,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=value,
    )


@dataclass(frozen=True, kw_only=True)
class GbfsAreaSensorEntityDescription(SensorEntityDescription):
    """Describes a GBFS area sensor."""

    value_fn: Callable[
        [Circle, Sequence[GbfsVehicle], Mapping[str, GbfsVehicleType]], float | None
    ]


AREA_VEHICLES_AVAILABLE = GbfsAreaSensorEntityDescription(
    key="vehicles_available",
    translation_key="vehicles_available",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda _circle, inside, _types: len(inside),
)


def _nearest_vehicle(
    circle: Circle,
    inside: Sequence[GbfsVehicle],
    _vehicle_types: Mapping[str, GbfsVehicleType],
) -> float | None:
    """Return the distance to the closest vehicle, to the decimeter.

    Vehicle positions are accurate to meters at best, so further digits are noise.
    """
    distance = nearest_m(circle, inside)
    return None if distance is None else round(distance, 1)


NEAREST_VEHICLE = GbfsAreaSensorEntityDescription(
    key="nearest_vehicle",
    translation_key="nearest_vehicle",
    device_class=SensorDeviceClass.DISTANCE,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfLength.METERS,
    suggested_display_precision=0,
    value_fn=_nearest_vehicle,
)


def _area_group_description(group: str) -> GbfsAreaSensorEntityDescription:
    """Describe the sensor counting one group's free vehicles in an area."""

    def value(
        _circle: Circle,
        inside: Sequence[GbfsVehicle],
        vehicle_types: Mapping[str, GbfsVehicleType],
    ) -> int:
        return sum(
            1
            for vehicle in inside
            if vehicle.vehicle_type_id is not None
            and (vehicle_type := vehicle_types.get(vehicle.vehicle_type_id)) is not None
            and vehicle_group(vehicle_type) == group
        )

    return GbfsAreaSensorEntityDescription(
        key=group,
        translation_key=group,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=value,
    )


async def async_setup_sensors(
    hass: HomeAssistant,
    entry: GbfsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors for each station and area subentry."""
    coordinator = entry.runtime_data
    groups = {
        group
        for vehicle_type in coordinator.data.vehicle_types.values()
        if (group := vehicle_group(vehicle_type)) is not None
    }
    present = [group for group in GROUPS if group in groups]
    group_descriptions = [_group_description(group) for group in present]
    area_descriptions = [
        AREA_VEHICLES_AVAILABLE,
        *(_area_group_description(group) for group in present),
        NEAREST_VEHICLE,
    ]
    for subentry_id, subentry in entry.subentries.items():
        if subentry.subentry_type == SUBENTRY_TYPE_AREA:
            async_add_entities(
                (
                    GbfsAreaSensor(coordinator, subentry, description)
                    for description in area_descriptions
                ),
                config_subentry_id=subentry_id,
            )
        elif subentry.subentry_type == SUBENTRY_TYPE_STATION:
            station = coordinator.data.stations.get(subentry.data[CONF_STATION_ID])
            descriptions = [VEHICLES_AVAILABLE]
            if station is None or station.is_virtual_station is not True:
                descriptions.append(DOCKS_AVAILABLE)
            descriptions.extend(group_descriptions)
            async_add_entities(
                (
                    GbfsStationSensor(coordinator, subentry, description)
                    for description in descriptions
                ),
                config_subentry_id=subentry_id,
            )


class GbfsStationSensor(CoordinatorEntity[GbfsCoordinator], SensorEntity):
    """A count at one GBFS station."""

    _attr_has_entity_name = True
    entity_description: GbfsSensorEntityDescription

    def __init__(
        self,
        coordinator: GbfsCoordinator,
        subentry: ConfigSubentry,
        description: GbfsSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._station_id: str = subentry.data[CONF_STATION_ID]
        system = coordinator.system
        system_id = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{system_id}_{self._station_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{system_id}_{self._station_id}")},
            name=subentry.title,
            manufacturer=system.operator or system.name,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the station is in the feed and installed."""
        station = self.coordinator.data.stations.get(self._station_id)
        return (
            super().available and station is not None and station.is_installed is True
        )

    @property
    @override
    def native_value(self) -> int | None:
        """Return the count."""
        data = self.coordinator.data
        return self.entity_description.value_fn(
            data.stations[self._station_id], data.vehicle_types
        )


class GbfsAreaSensor(CoordinatorEntity[GbfsCoordinator], SensorEntity):
    """A count, or a distance, of the free-floating vehicles in one area."""

    _attr_has_entity_name = True
    entity_description: GbfsAreaSensorEntityDescription

    def __init__(
        self,
        coordinator: GbfsCoordinator,
        subentry: ConfigSubentry,
        description: GbfsAreaSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._subentry = subentry
        self._circle: Circle | None = None
        system = coordinator.system
        # The subentry ID, not its unique ID: moving an area changes the latter.
        area_id = f"{coordinator.config_entry.unique_id}_area_{subentry.subentry_id}"
        self._attr_unique_id = f"{area_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, area_id)},
            name=subentry.title,
            manufacturer=system.operator or system.name,
            entry_type=DeviceEntryType.SERVICE,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Compute the area, then follow its zone or tracker when it has one."""
        self._async_recompute()
        await super().async_added_to_hass()
        if (entity_id := followed_entity_id(self._subentry)) is None:
            return
        # A tracker that lists only the zones it's in is placed at one of them,
        # so a tracker area also follows every zone.
        domains = (
            set() if circle_kind(self._subentry) is CircleKind.ZONE else {ZONE_DOMAIN}
        )
        tracked = async_track_state_change_filtered(
            self.hass,
            TrackStates(False, {entity_id}, domains),
            self._async_followed_changed,
        )
        self.async_on_remove(tracked.async_remove)

    @callback
    def _async_recompute(self) -> None:
        """Scan the area's vehicles once, for the state written next."""
        data = self.coordinator.data
        circle = subentry_circle(self.hass, self._subentry)
        if circle is None or data.vehicles is None:
            self._circle = None
            self._attr_available = False
            self._attr_native_value = None
            return
        self._circle = circle
        self._attr_available = True
        # Rentable as of now: counts are taken here only, at each poll and
        # when the area moves. A vehicle whose availability ends between two
        # polls stays counted until the next one (every minute) recounts.
        inside = vehicles_in(circle, data.vehicles, dt_util.utcnow())
        self._attr_native_value = self.entity_description.value_fn(
            circle, inside, data.vehicle_types
        )

    @callback
    def _async_followed_changed(self, event: Event[EventStateChangedData]) -> None:
        """Re-count when the zone or tracker appears, goes away, moves or resizes."""
        # Other changes (who is in a zone, a tracker's battery, a zone the
        # tracker isn't placed in) don't move the area.
        if subentry_circle(self.hass, self._subentry) == self._circle:
            return
        self._async_recompute()
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Re-count with the new vehicles."""
        self._async_recompute()
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return if vehicles were fetched and the area has a circle."""
        return super().available and self._attr_available
