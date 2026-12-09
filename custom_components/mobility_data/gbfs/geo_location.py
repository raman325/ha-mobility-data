"""Map events of a GBFS system: the free vehicles of areas shown on the map."""

from collections.abc import Mapping
from functools import partial
from heapq import heappop, heappush
from typing import override

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import GbfsVehicle, GbfsVehicleType

from homeassistant.components.geo_location import (
    DOMAIN as GEO_LOCATION_DOMAIN,
    GeolocationEntityStateAttribute,
    GeolocationEvent,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    DEVICE_DEFAULT_NAME,
    MAX_LENGTH_STATE_ENTITY_ID,
    EntityStateAttribute,
    UnitOfLength,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    EntityPlatform,
    async_get_current_platform,
)
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.hass_dict import HassKey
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
        self.vehicle_id = vehicle.id
        self.vehicle_type_id = vehicle.vehicle_type_id
        vehicle_type = (
            None
            if vehicle.vehicle_type_id is None
            else vehicle_types.get(vehicle.vehicle_type_id)
        )
        group = None if vehicle_type is None else vehicle_group(vehicle_type)
        key, self._attr_icon = VEHICLE_EVENT if group is None else GROUP_EVENTS[group]
        published = None if vehicle_type is None else vehicle_type.name
        # A blank name is no name.
        self._published_name = published if published and published.strip() else None
        if self._published_name:
            self._attr_name = self._published_name
        else:
            self._attr_translation_key = key
        self._name_key = f"component.{DOMAIN}.entity.{GEO_LOCATION_DOMAIN}.{key}.name"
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

    def object_id_name(self, translations: Mapping[str, str]) -> str:
        """Return the name Home Assistant would derive the entity ID from.

        That's the published name, else the translated one in the language of
        entity IDs (``translations``, the platform's), else the default name
        (see ``Entity.suggested_object_id`` and the platform's add).
        """
        return (
            self._published_name
            or translations.get(self._name_key)
            or DEVICE_DEFAULT_NAME
        )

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
        """Note the event is shown, or remove it if it shouldn't be anymore.

        That's when its vehicle left meanwhile, or when its system started
        unloading: unloading removes only the events already added, so one
        whose add was under way would stay.
        """
        await super().async_added_to_hass()
        self.added = True
        if self.gone or not _is_running(self._config_entry):
            # Not at once: the platform writes the state after this returns.
            self.async_remove_in_task(eager_start=False)

    @property
    def _config_entry(self) -> ConfigEntry:
        """Return the config entry of the event's platform, once added."""
        entry = self.platform.config_entry
        assert entry is not None
        return entry

    @callback
    def async_remove_in_task(self, *, eager_start: bool = True) -> None:
        """Remove the event in a task of its config entry."""
        self._config_entry.async_create_task(
            self.hass,
            self.async_remove(),
            f"{DOMAIN} remove {self.entity_id}",
            eager_start=eager_start,
        )


def _is_running(entry: ConfigEntry) -> bool:
    """Return whether a system is set up or setting up, not unloading or unloaded."""
    return entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)


class _EntityIds:
    """Picks map events' entity IDs the way Home Assistant does, without its search.

    Events share names and have no unique IDs, so for each event Home
    Assistant tries ``<name>``, ``<name>_2``, ``<name>_3``, … until one is
    free: quadratic in the events of one name, all in the event loop. This
    picks by the same rule, the lowest free number first, from the numbers
    of each name it holds and those it freed. So the IDs are those Home
    Assistant gives events added one by one, but for the cut names
    :meth:`_entity_id` describes.

    One serves every system (see :data:`DATA_ENTITY_IDS`): systems often
    share names, and each would see the other's numbers as taken by some
    other entity, trying them all at every event, and could hand out the
    same ID to events not added yet. It holds no system: only Home Assistant
    and its numbers, which removed events free, so a system reloading frees
    and takes its numbers like any other. A name's numbers are forgotten
    once none is held, so nothing stays once every system has unloaded.

    An ID is fixed when handed out, though. Should another entity have a
    state for it by the time the event is added, the platform doesn't add
    the event (see ``GbfsMapManager._async_event_ended``); should another
    entity have registered it, the platform adds the event under an ID of
    its own picking instead (``scooter_3`` becomes ``scooter_3_2``).
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize with no numbers held."""
        self._hass = hass
        self._registry = er.async_get(hass)
        # For each preferred entity ID: the lowest number not tried yet, the
        # numbers below it not held (freed, or taken by other entities), and
        # how many numbers are held.
        self._next: dict[str, int] = {}
        self._free: dict[str, list[int]] = {}
        self._holders: dict[str, int] = {}
        # The IDs handed out and not freed yet: their events may not have
        # been added, so neither states nor the registry know them yet.
        self._held: set[str] = set()

    @staticmethod
    def _entity_id(preferred: str, number: int) -> str:
        """Return the entity ID with a number, as the entity registry makes it.

        Except that a cut leaving ``_`` before the number's suffix drops it:
        the registry's ``…__2`` is no valid entity ID to set on an entity.
        """
        if number == 1:
            return preferred[:MAX_LENGTH_STATE_ENTITY_ID].rstrip("_")
        suffix = f"_{number}"
        cut = preferred[: MAX_LENGTH_STATE_ENTITY_ID - len(suffix)].rstrip("_")
        return f"{cut}{suffix}"

    def _available(self, entity_id: str) -> bool:
        """Return whether no entity has the ID, by state or registration, or soon."""
        return (
            entity_id not in self._held
            and not self._registry.async_is_registered(entity_id)
            and self._hass.states.async_available(entity_id)
        )

    @callback
    def async_take(self, name: str) -> tuple[str, CALLBACK_TYPE]:
        """Return the lowest free entity ID for a name, and a callback freeing it."""
        preferred = f"{GEO_LOCATION_DOMAIN}.{slugify(name)}"
        free = self._free.setdefault(preferred, [])
        taken: list[int] = []
        number: int | None = None
        while free and number is None:
            candidate = heappop(free)
            if self._available(self._entity_id(preferred, candidate)):
                number = candidate
            else:
                taken.append(candidate)
        while number is None:
            candidate = self._next.get(preferred, 1)
            self._next[preferred] = candidate + 1
            if self._available(self._entity_id(preferred, candidate)):
                number = candidate
            else:
                taken.append(candidate)
        # Taken by other entities for now: tried again for later events.
        for candidate in taken:
            heappush(free, candidate)
        entity_id = self._entity_id(preferred, number)
        self._held.add(entity_id)
        self._holders[preferred] = self._holders.get(preferred, 0) + 1

        @callback
        def async_free() -> None:
            self._held.discard(entity_id)
            if holders := self._holders[preferred] - 1:
                self._holders[preferred] = holders
                heappush(free, number)
                return
            # None held: trying from 1 again finds the same lowest free one.
            del self._holders[preferred], self._next[preferred], self._free[preferred]

        return entity_id, async_free


# The map events' entity IDs, shared by every system.
DATA_ENTITY_IDS: HassKey[_EntityIds] = HassKey(f"{DOMAIN}_map_entity_ids")


class GbfsMapManager:
    """Keeps one event per free vehicle in a system's areas shown on the map."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GbfsConfigEntry,
        areas: list[ConfigSubentry],
        platform: EntityPlatform,
        entity_ids: _EntityIds,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Initialize the manager for the areas shown on the map."""
        self._hass = hass
        self._entry = entry
        self._areas = areas
        self._platform = platform
        self._async_add_entities = async_add_entities
        self._events: dict[str, GbfsVehicleEvent] = {}
        self._entity_ids = entity_ids
        # The areas' circles at the last recompute: None for an area without.
        self._circles: list[Circle | None] = []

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
        given to the state tracker would run in an executor thread. Changes
        that move no circle (who is in a zone, a tracker's battery) rescan
        nothing.
        """
        if (circles := self._area_circles()) == self._circles:
            return
        self.async_recompute(circles)

    def _area_circles(self) -> list[Circle | None]:
        """Return each area's circle now, or None for an area without one."""
        return [subentry_circle(self._hass, area) for area in self._areas]

    @callback
    def async_recompute(self, circles: list[Circle | None] | None = None) -> None:
        """Add, move and remove events to match the vehicles in the areas now.

        ``circles`` are the areas' circles now, if just taken. Without
        vehicles that can be trusted (the last poll failed, or its vehicle
        fetch did), no vehicle is shown: a stale pin may be long gone. An
        area that has no circle now adds no vehicles.

        Nothing changes unless the system is set up or setting up: unloading
        removes the events before it stops the listeners, and a failed
        unload may have removed them without stopping the listeners at all.
        """
        if not _is_running(self._entry):
            return
        coordinator = self._entry.runtime_data
        data = coordinator.data
        self._circles = self._area_circles() if circles is None else circles
        wanted: dict[str, tuple[GbfsVehicle, float]] = {}
        if coordinator.last_update_success and data.vehicles is not None:
            placed = [circle for circle in self._circles if circle is not None]
            wanted = vehicles_in_any(placed, data.vehicles, dt_util.utcnow())
        for vehicle_id in [vid for vid in self._events if vid not in wanted]:
            self._async_retire(self._events.pop(vehicle_id))
        new: list[GbfsVehicleEvent] = []
        for vehicle_id, (vehicle, distance_m) in wanted.items():
            event = self._events.get(vehicle_id)
            if event is not None and event.vehicle_type_id == vehicle.vehicle_type_id:
                event.update_from(vehicle, distance_m)
                continue
            if event is not None:
                # Forgotten first: retiring an added event removes it at once.
                self._async_retire(self._events.pop(vehicle_id))
            event = GbfsVehicleEvent(
                vehicle, distance_m, data.vehicle_types, self._hass.config.units
            )
            self._events[vehicle_id] = event
            new.append(event)
        if not new:
            return
        # Named after every leaving event is retired, as the platform, adding
        # them after that, would: an added event's removal frees its ID.
        translations = self._platform.platform_data.object_id_platform_translations
        for event in new:
            event.entity_id, free = self._entity_ids.async_take(
                event.object_id_name(translations)
            )
            # Called when the event is removed, or isn't added: an event gone
            # before its add keeps its ID until then, as it's added under it.
            event.async_on_remove(partial(self._async_event_ended, event, free))
        self._async_add_entities(new)

    @callback
    def _async_event_ended(self, event: GbfsVehicleEvent, free: CALLBACK_TYPE) -> None:
        """Free an event's entity ID; forget the event if it's still current.

        Only an event the platform removed on its own, or didn't add (its
        entity ID taken meanwhile, say), is still current: the next update
        makes its vehicle a new one. An event retired is forgotten already.
        """
        free()
        if self._events.get(event.vehicle_id) is event:
            del self._events[event.vehicle_id]

    @callback
    def _async_retire(self, event: GbfsVehicleEvent) -> None:
        """Remove an event, or have it remove itself once the platform adds it.

        Before its add starts, removing would fail: the event has no ``hass``
        yet. While the add runs, removing would race it: the add finishes
        after the removal and writes the state again, which then stays. So an
        event not added yet is marked gone, and removes itself once added.
        """
        if event.added:
            event.async_remove_in_task()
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
    if not areas:
        return
    if (entity_ids := hass.data.get(DATA_ENTITY_IDS)) is None:
        entity_ids = hass.data[DATA_ENTITY_IDS] = _EntityIds(hass)
    GbfsMapManager(
        hass, entry, areas, async_get_current_platform(), entity_ids, async_add_entities
    ).async_start()
