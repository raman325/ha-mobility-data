"""Map events of a GBFS system: the free vehicles of areas shown on the map."""

from collections.abc import Mapping
from typing import override

from aiomobilitydatabase.feeds import GbfsVehicle, GbfsVehicleType

from homeassistant.components.geo_location import (
    GeolocationEntityStateAttribute,
    GeolocationEvent,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityStateAttribute, UnitOfLength
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DistanceConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM, UnitSystem

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.zones import async_track_circles, subentry_circle

from .area import vehicles_in_any
from .const import CONF_SHOW_ON_MAP, SUBENTRY_TYPE_AREA
from .coordinator import GbfsConfigEntry
from .sensor import vehicle_group

# Each sensor group's event name (a translation key) and icon: the icon its
# sensors have in icons.json. Events aren't in the entity registry, through
# which icons.json icons reach the frontend, so they set theirs here.
GROUP_EVENTS: dict[str, tuple[str, str]] = {
    "classic_bikes": ("classic_bike", "mdi:bicycle"),
    "e_bikes": ("e_bike", "mdi:bicycle-electric"),
    "cargo_bikes": ("cargo_bike", "mdi:bicycle-cargo"),
    "scooters": ("scooter", "mdi:scooter-electric"),
    "mopeds": ("moped", "mdi:moped-electric"),
    "cars": ("car", "mdi:car"),
    "other_vehicles": ("other_vehicle", "mdi:dots-horizontal-circle-outline"),
}
# The event name and icon of a vehicle without a known, grouped type.
VEHICLE_EVENT = ("vehicle", "mdi:map-marker")


class GbfsVehicleEvent(GeolocationEvent):
    """A free vehicle in an area shown on the map.

    Its name and icon follow the vehicle's type when the event is made: a
    vehicle whose type changes gets a new event.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_source = DOMAIN
    # Positions change with every ride: their history is noise.
    _unrecorded_attributes = frozenset(
        {
            GeolocationEntityStateAttribute.SOURCE,
            EntityStateAttribute.LATITUDE,
            EntityStateAttribute.LONGITUDE,
        }
    )

    def __init__(
        self,
        vehicle: GbfsVehicle,
        distance_m: float,
        vehicle_types: Mapping[str, GbfsVehicleType],
        units: UnitSystem,
    ) -> None:
        """Name the event after the vehicle's type, and place it."""
        self.vehicle_type_id = vehicle.vehicle_type_id
        vehicle_type = (
            None
            if vehicle.vehicle_type_id is None
            else vehicle_types.get(vehicle.vehicle_type_id)
        )
        group = None if vehicle_type is None else vehicle_group(vehicle_type)
        key, self._attr_icon = VEHICLE_EVENT if group is None else GROUP_EVENTS[group]
        if vehicle_type is not None and vehicle_type.name:
            self._attr_name = vehicle_type.name
        else:
            self._attr_translation_key = key
        # GeolocationEvent has no unit conversion: done here, as core's
        # feed integrations do.
        self._feet = units is US_CUSTOMARY_SYSTEM
        self._attr_unit_of_measurement = (
            UnitOfLength.FEET if self._feet else UnitOfLength.METERS
        )
        # Whether the platform has added it, and whether its vehicle left
        # before that: see GbfsMapManager._async_retire.
        self.added = False
        self.gone = False
        self._place(vehicle, distance_m)

    def _place(self, vehicle: GbfsVehicle, distance_m: float) -> bool:
        """Set the event's distance and position; return whether they changed."""
        distance = (
            DistanceConverter.convert(
                distance_m, UnitOfLength.METERS, UnitOfLength.FEET
            )
            if self._feet
            else distance_m
        )
        place = (distance, vehicle.latitude, vehicle.longitude)
        if place == (self._attr_distance, self._attr_latitude, self._attr_longitude):
            return False
        self._attr_distance, self._attr_latitude, self._attr_longitude = place
        return True

    @callback
    def update_from(self, vehicle: GbfsVehicle, distance_m: float) -> None:
        """Move the event to the vehicle's latest position and distance.

        Before the platform has added it, only the values change: adding
        writes the latest of them.
        """
        if self._place(vehicle, distance_m) and self.added:
            self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Note the event is shown, or remove it if its vehicle left meanwhile."""
        await super().async_added_to_hass()
        self.added = True
        if self.gone:
            # Not at once: the platform writes the state after this returns.
            self.hass.async_create_task(self.async_remove(), eager_start=False)


class GbfsMapManager:
    """Keeps one event per free vehicle in a system's areas shown on the map."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GbfsConfigEntry,
        areas: list[ConfigSubentry],
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Initialize the manager for the areas shown on the map."""
        self._hass = hass
        self._entry = entry
        self._areas = areas
        self._async_add_entities = async_add_entities
        self._events: dict[str, GbfsVehicleEvent] = {}

    @callback
    def async_start(self) -> None:
        """Show the vehicles now, then again at each poll and whenever an area moves."""
        self.async_recompute()
        self._entry.async_on_unload(
            self._entry.runtime_data.async_add_listener(self.async_recompute)
        )
        self._entry.async_on_unload(
            async_track_circles(self._hass, self._areas, self._async_area_changed)
        )

    @callback
    def _async_area_changed(self, _event: Event[EventStateChangedData]) -> None:
        """Show the vehicles again when a zone or tracker an area follows changes.

        A callback, so it runs in the event loop: a plain function (or lambda)
        given to the state tracker would run in an executor thread.
        """
        self.async_recompute()

    @callback
    def async_recompute(self) -> None:
        """Add, move and remove events to match the vehicles in the areas now.

        Without vehicles that can be trusted (the last poll failed, or its
        vehicle fetch did), no vehicle is shown: a stale pin may be long gone.
        An area that has no circle now adds no vehicles.
        """
        coordinator = self._entry.runtime_data
        data = coordinator.data
        wanted: dict[str, tuple[GbfsVehicle, float]] = {}
        if coordinator.last_update_success and data.vehicles is not None:
            circles = [
                circle
                for area in self._areas
                if (circle := subentry_circle(self._hass, area)) is not None
            ]
            wanted = vehicles_in_any(circles, data.vehicles, dt_util.utcnow())
        for vehicle_id in [vid for vid in self._events if vid not in wanted]:
            self._async_retire(self._events.pop(vehicle_id))
        new: list[GbfsVehicleEvent] = []
        for vehicle_id, (vehicle, distance_m) in wanted.items():
            event = self._events.get(vehicle_id)
            if event is not None and event.vehicle_type_id == vehicle.vehicle_type_id:
                event.update_from(vehicle, distance_m)
                continue
            if event is not None:
                self._async_retire(event)
            event = GbfsVehicleEvent(
                vehicle, distance_m, data.vehicle_types, self._hass.config.units
            )
            self._events[vehicle_id] = event
            new.append(event)
        if new:
            self._async_add_entities(new)

    @callback
    def _async_retire(self, event: GbfsVehicleEvent) -> None:
        """Remove an event, or have it remove itself once the platform adds it.

        Removing an entity the platform hasn't added yet would fail.
        """
        if event.added:
            self._entry.async_create_task(
                self._hass, event.async_remove(), f"{DOMAIN} remove {event.entity_id}"
            )
        else:
            event.gone = True


@callback
def async_setup_geo_location(
    hass: HomeAssistant,
    entry: GbfsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Show the free vehicles of the system's areas shown on the map, if any."""
    areas = [
        subentry
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_TYPE_AREA
        and subentry.data.get(CONF_SHOW_ON_MAP, False)
    ]
    if areas:
        GbfsMapManager(hass, entry, areas, async_add_entities).async_start()
