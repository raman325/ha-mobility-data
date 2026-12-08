"""Device trackers of a GTFS feed: the vehicles of departures."""

from typing import override

from aiomobilitydatabase import EntityType

from homeassistant.components.device_tracker import TrackerEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_TYPE_STOP, SUBENTRY_TYPE_TRIP
from .coordinator import (
    Departure,
    GtfsConfigEntry,
    GtfsRealtimeCoordinator,
    subentries_of_type,
)
from .entity import GtfsSubentryEntity, shown_headsign, vocabulary

NEXT_VEHICLE = EntityDescription(key="next_vehicle", translation_key="next_vehicle")


@callback
def async_setup_device_trackers(
    entry: GtfsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add each board's and trip's tracker once the feed was first polled.

    Only a feed with a vehicle positions source has them.
    """
    coordinator = entry.runtime_data.realtime

    @callback
    def add_entities() -> None:
        if EntityType.VEHICLE_POSITIONS not in coordinator.layers:
            return
        for subentry in (
            *subentries_of_type(entry, SUBENTRY_TYPE_STOP),
            *subentries_of_type(entry, SUBENTRY_TYPE_TRIP),
        ):
            async_add_entities(
                [GtfsNextVehicleTracker(coordinator, subentry, NEXT_VEHICLE)],
                config_subentry_id=subentry.subentry_id,
            )

    coordinator.async_when_ready(add_entities)


class GtfsNextVehicleTracker(GtfsSubentryEntity, TrackerEntity):
    """The vehicle of a board's or trip's first departure that has one placed.

    Unavailable while none has.
    """

    def __init__(
        self,
        coordinator: GtfsRealtimeCoordinator,
        subentry: ConfigSubentry,
        description: EntityDescription,
    ) -> None:
        """Initialize the tracker."""
        super().__init__(coordinator, subentry, description)
        self._row: Departure | None = None
        self._async_recompute()

    @callback
    def _async_recompute(self) -> None:
        """Find the first departure whose vehicle has a position."""
        data = self.coordinator.data_or_none
        rows = data.departures[self._subentry.subentry_id] if data else ()
        self._row = next(
            (
                row
                for row in rows
                if row.vehicle is not None
                and row.vehicle.latitude is not None
                and row.vehicle.longitude is not None
            ),
            None,
        )
        if (row := self._row) is None or (vehicle := row.vehicle) is None:
            self._attr_latitude = self._attr_longitude = None
            self._attr_extra_state_attributes = {}
            return
        self._attr_latitude = vehicle.latitude
        self._attr_longitude = vehicle.longitude
        # The departure the vehicle runs, and how full it is.
        self._attr_extra_state_attributes = {
            "route_id": row.route_id,
            "route_name": row.route.display_name if row.route is not None else None,
            "headsign": shown_headsign(row),
            "trip_id": row.trip_id,
            "occupancy_status": vocabulary(vehicle.occupancy_status),
        }

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Follow the vehicle of the new departures."""
        self._async_recompute()
        super()._handle_coordinator_update()

    @property
    @override
    def entity_category(self) -> EntityCategory | None:
        """Return None: a tracker is diagnostic, but the vehicle is the board's."""
        return None

    @property
    @override
    def force_update(self) -> bool:
        """Return False: a vehicle that hasn't moved is no new state."""
        return False

    @property
    @override
    def available(self) -> bool:
        """Return if a departure has a placed vehicle."""
        return super().available and self._row is not None
