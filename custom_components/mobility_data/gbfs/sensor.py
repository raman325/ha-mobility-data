"""Sensors of GBFS stations and areas."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import override

from aiomobilitydatabase.feeds import (
    GbfsFormFactor,
    GbfsPropulsionType,
    GbfsStation,
    GbfsVehicleType,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.mobility_data.const import DOMAIN

from .area import Ranking
from .const import CONF_STATION_ID, SUBENTRY_TYPE_AREA, SUBENTRY_TYPE_STATION
from .coordinator import GbfsConfigEntry, GbfsCoordinator
from .entity import GbfsAreaEntity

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


# The singular key of each sensor group: the closest-vehicle trackers'
# vehicle_group value and the name (a translation key) of its map events.
VEHICLE_GROUP_KEYS = {
    "classic_bikes": "classic_bike",
    "e_bikes": "e_bike",
    "cargo_bikes": "cargo_bike",
    "scooters": "scooter",
    "mopeds": "moped",
    "cars": "car",
    "other_vehicles": "other_vehicle",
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

    value_fn: Callable[[Ranking, Mapping[str, GbfsVehicleType]], float | None]


AREA_VEHICLES_AVAILABLE = GbfsAreaSensorEntityDescription(
    key="vehicles_available",
    translation_key="vehicles_available",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda ranked, _types: len(ranked),
)


def _nearest_vehicle(
    ranked: Ranking, _vehicle_types: Mapping[str, GbfsVehicleType]
) -> float | None:
    """Return the distance to the closest vehicle, to the decimeter.

    Vehicle positions are accurate to meters at best, so further digits are noise.
    """
    return round(ranked[0][1], 1) if ranked else None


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

    def value(ranked: Ranking, vehicle_types: Mapping[str, GbfsVehicleType]) -> int:
        return sum(
            1
            for vehicle, _distance in ranked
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
                    GbfsAreaSensor(coordinator.areas[subentry_id], description)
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


class GbfsAreaSensor(GbfsAreaEntity, SensorEntity):
    """A count, or a distance, of the free-floating vehicles in one area."""

    entity_description: GbfsAreaSensorEntityDescription

    @property
    @override
    def native_value(self) -> float | None:
        """Return the count or distance from the area's latest ranking."""
        return self.entity_description.value_fn(
            self._area.ranked, self._area.vehicle_types
        )
