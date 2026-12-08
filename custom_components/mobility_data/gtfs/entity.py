"""Base entities of a GTFS subentry."""

from collections.abc import Sequence
from enum import Enum
from typing import override

from aiomobilitydatabase.feeds import StopArrival, UpcomingTrip

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.mobility_data.const import DOMAIN

from .coordinator import (
    Departure,
    GtfsRealtimeCoordinator,
    KeptStation,
    NearbyRead,
    OnDemandRead,
    nearby_signal,
)


def vocabulary(value: Enum | None) -> str | None:
    """Return a GTFS vocabulary value as a state attribute: its name, lowercase."""
    return value.name.lower() if value is not None else None


def shown_headsign(row: Departure) -> str | None:
    """Return the headsign a departure shows where it is boarded.

    The boarding stop's own headsign where the schedule sets one, else the
    trip's: what a board's headsign filter matches.
    """
    if isinstance(row, UpcomingTrip):
        return row.origin_stop_headsign or row.headsign
    return row.stop_headsign or row.headsign


def nearby_rows(
    read: NearbyRead, rows: Sequence[Departure]
) -> list[tuple[StopArrival, KeptStation]]:
    """Return a nearby board's departures at the stations it keeps now.

    Each with its station. Departures read before a move dropped their
    station are left out until the poll the move asked for.
    """
    stations = {
        stop_id: kept for kept in read.stations for stop_id in kept.station.stop_ids
    }
    return [
        (row, kept)
        for row in rows
        if isinstance(row, StopArrival)
        and (kept := stations.get(row.stop_id)) is not None
    ]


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


class GtfsNearbyEntity(GtfsSubentryEntity):
    """An entity of a nearby board, unavailable while its tracker has no position.

    It is written again whenever the tracker moves, between polls too.
    """

    @property
    def _read(self) -> NearbyRead:
        """Return the stations the board keeps now."""
        return self.coordinator.nearby[self._subentry.subentry_id]

    @override
    async def async_added_to_hass(self) -> None:
        """Show each move of the board's tracker."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                nearby_signal(self._subentry.subentry_id),
                self.async_write_ha_state,
            )
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the departures were read and the tracker has a position."""
        return super().available and self._read.circle is not None
