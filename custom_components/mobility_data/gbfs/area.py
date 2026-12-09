"""Free-floating vehicles inside area subentries' circles, and their ranking."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
import logging
from operator import itemgetter

from aiomobilitydatabase import Circle
from aiomobilitydatabase.feeds import (
    GbfsVehicle,
    GbfsVehicleType,
    great_circle_m,
    in_circle,
)

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.util import dt as dt_util

from custom_components.mobility_data.zones import async_track_circles, subentry_circle

from .coordinator import GbfsConfigEntry, entry_is_running

_LOGGER = logging.getLogger(__name__)


def vehicles_in(
    circle: Circle, vehicles: Iterable[GbfsVehicle], now: datetime
) -> list[GbfsVehicle]:
    """Return the free-floating vehicles inside the circle known to be rentable now.

    Vehicles at a station are left out: the station's sensors count them. A
    vehicle that is reserved, disabled or past its ``available_until`` isn't
    counted, nor one whose status is unknown (a flag left out, or an
    ``available_until`` that can't be read).
    """
    return [
        vehicle
        for vehicle in vehicles
        if vehicle.station_id is None
        and vehicle.is_available(now) is True
        and vehicle.latitude is not None
        and vehicle.longitude is not None
        and in_circle(circle, vehicle.latitude, vehicle.longitude)
    ]


def distances_in(
    circle: Circle, vehicles: Iterable[GbfsVehicle], now: datetime
) -> list[tuple[GbfsVehicle, float]]:
    """Return the vehicles :func:`vehicles_in` counts, each with its distance.

    The distance is from the circle's center, in meters. Listed in feed order.
    """
    distances = []
    for vehicle in vehicles_in(circle, vehicles, now):
        # vehicles_in keeps only vehicles with a position.
        assert vehicle.latitude is not None and vehicle.longitude is not None
        distances.append(
            (
                vehicle,
                great_circle_m(
                    circle.latitude,
                    circle.longitude,
                    vehicle.latitude,
                    vehicle.longitude,
                ),
            )
        )
    return distances


def nearest_m(circle: Circle, vehicles: Iterable[GbfsVehicle]) -> float | None:
    """Return the distance in meters from the circle's center to the closest vehicle."""
    return min(
        (
            great_circle_m(
                circle.latitude, circle.longitude, vehicle.latitude, vehicle.longitude
            )
            for vehicle in vehicles
            if vehicle.latitude is not None and vehicle.longitude is not None
        ),
        default=None,
    )


def vehicles_in_any(
    circles: Iterable[Circle], vehicles: Sequence[GbfsVehicle], now: datetime
) -> dict[str, tuple[GbfsVehicle, float]]:
    """Return the vehicles inside any circle, each with its nearest center's distance.

    The same vehicles :func:`vehicles_in` counts, keyed by vehicle ID: a
    vehicle inside several circles is listed once, with the distance in
    meters to the nearest of their centers. Vehicle IDs are unique by the
    spec; should two vehicles share one, the nearer is kept, or the first
    listed when equally near.

    Listed in the order the circles first take them in: the first circle's
    vehicles in feed order, then each later circle's vehicles not listed yet.
    """
    nearest: dict[str, tuple[GbfsVehicle, float]] = {}
    for circle in circles:
        for vehicle, distance in distances_in(circle, vehicles, now):
            if (kept := nearest.get(vehicle.id)) is None or distance < kept[1]:
                nearest[vehicle.id] = (vehicle, distance)
    return nearest


class AreaVehicles:
    """The vehicles one area counts, nearest first, for its entities.

    Kept only while something listens: the first listener ranks it and
    follows the coordinator and the area's circle, and the last one to
    leave stops that, so with no entity enabled the coordinator stops
    polling. Without listeners, :attr:`ranked` isn't maintained.

    While followed, it is ranked at each poll and whenever the area's
    circle moves, then each listener is told. Entities listen here, never
    to the coordinator directly, so none reads a ranking from before the
    poll.
    """

    def __init__(
        self, hass: HomeAssistant, entry: GbfsConfigEntry, subentry: ConfigSubentry
    ) -> None:
        """Initialize the area's ranking; its first listener fills it."""
        self.hass = hass
        self.entry = entry
        self.subentry = subentry
        # The circle at the last ranking: None when the area can't be placed.
        self.circle: Circle | None = None
        # The counted vehicles with their distances from the center in
        # meters, nearest first; equally near ones in feed order. Empty
        # while unavailable.
        self.ranked: tuple[tuple[GbfsVehicle, float], ...] = ()
        # Whether the last poll and its vehicle fetch succeeded and the area
        # is placed.
        self.available = False
        self._listeners: dict[object, CALLBACK_TYPE] = {}
        # What stops following the coordinator and the circle; empty while
        # not following them.
        self._unsubscribers: list[CALLBACK_TYPE] = []
        # Stops following if the system unloads while something still listens.
        entry.async_on_unload(self._async_unsubscribe)

    @property
    def vehicle_types(self) -> Mapping[str, GbfsVehicleType]:
        """Return the system's vehicle types, by ID."""
        return self.entry.runtime_data.data.vehicle_types

    @callback
    def async_add_listener(self, update_callback: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call ``update_callback`` after each ranking; return what stops it.

        The first listener ranks the area now and starts following the
        coordinator and the circle, unless the system is unloading.
        """
        if not self._listeners and entry_is_running(self.entry):
            self._async_subscribe()
        token = object()
        self._listeners[token] = update_callback

        @callback
        def remove_listener() -> None:
            del self._listeners[token]
            if not self._listeners:
                self._async_unsubscribe()

        return remove_listener

    @callback
    def _async_subscribe(self) -> None:
        """Rank now, then at each poll and whenever the circle moves."""
        self._async_rank()
        self._unsubscribers = [
            self.entry.runtime_data.async_add_listener(self._async_update),
            async_track_circles(
                self.hass, [self.subentry], self._async_followed_changed
            ),
        ]

    @callback
    def _async_unsubscribe(self) -> None:
        """Stop following the coordinator and the circle, if following them."""
        # Cleared first: the coordinator's remover fails if called twice.
        unsubscribers, self._unsubscribers = self._unsubscribers, []
        for unsubscribe in unsubscribers:
            unsubscribe()

    @callback
    def _async_rank(self) -> None:
        """Rank the area's vehicles as of now."""
        coordinator = self.entry.runtime_data
        vehicles = coordinator.data.vehicles
        self.circle = circle = subentry_circle(self.hass, self.subentry)
        if circle is None or not coordinator.last_update_success or vehicles is None:
            self.available = False
            self.ranked = ()
            return
        self.available = True
        # Rentable as of now: a vehicle whose availability ends between two
        # polls stays ranked until the next one (every minute) re-ranks.
        # sorted is stable: equally near vehicles keep the feed's order.
        self.ranked = tuple(
            sorted(distances_in(circle, vehicles, dt_util.utcnow()), key=itemgetter(1))
        )

    @callback
    def _async_update(self) -> None:
        """Re-rank and tell the listeners, unless the system is unloading.

        Unloading removes the entities before it stops this, and a failed
        unload never stops it. A listener that fails is logged, and the
        others are still told.
        """
        if not entry_is_running(self.entry):
            return
        self._async_rank()
        for update_callback in list(self._listeners.values()):
            try:
                update_callback()
            except Exception:
                _LOGGER.exception(
                    "Unexpected error updating listener %s for area %s of %s",
                    id(update_callback),
                    self.subentry.title,
                    self.entry.title,
                )

    @callback
    def _async_followed_changed(self, _event: Event[EventStateChangedData]) -> None:
        """Re-rank when the zone or tracker appears, goes away, moves or resizes."""
        # Other changes (who is in a zone, a tracker's battery, a zone the
        # tracker isn't placed in) don't move the area.
        if subentry_circle(self.hass, self.subentry) == self.circle:
            return
        self._async_update()
