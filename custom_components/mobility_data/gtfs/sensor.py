"""Sensors of a GTFS feed."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, override

from aiomobilitydatabase.feeds import UpcomingTrip

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_TYPE_STOP, SUBENTRY_TYPE_TRIP
from .coordinator import Departure, GtfsConfigEntry, subentries_of_type
from .entity import GtfsSubentryEntity


@dataclass(frozen=True, kw_only=True)
class GtfsDepartureSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of one of a board's departures."""

    # Which departure, from 0 for the next one.
    index: int


DEPARTURE_SENSORS = (
    GtfsDepartureSensorEntityDescription(
        key="next_departure",
        translation_key="next_departure",
        device_class=SensorDeviceClass.TIMESTAMP,
        index=0,
    ),
    GtfsDepartureSensorEntityDescription(
        key="second_departure",
        translation_key="second_departure",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        index=1,
    ),
    GtfsDepartureSensorEntityDescription(
        key="third_departure",
        translation_key="third_departure",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        index=2,
    ),
)


@callback
def async_setup_sensors(
    entry: GtfsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add each board's and trip's sensors once the feed was first polled."""
    coordinator = entry.runtime_data.realtime

    @callback
    def add_entities() -> None:
        for subentry in (
            *subentries_of_type(entry, SUBENTRY_TYPE_STOP),
            *subentries_of_type(entry, SUBENTRY_TYPE_TRIP),
        ):
            async_add_entities(
                (
                    GtfsDepartureSensor(coordinator, subentry, description)
                    for description in DEPARTURE_SENSORS
                ),
                config_subentry_id=subentry.subentry_id,
            )

    coordinator.async_when_ready(add_entities)


def departure_attributes(row: Departure) -> dict[str, Any]:
    """Return the state attributes of a departure."""
    attributes: dict[str, Any] = {
        "route_id": row.route_id,
        "route_name": row.route.display_name if row.route is not None else None,
        "headsign": row.headsign,
        "scheduled_departure": row.scheduled_departure,
        "predicted_departure": row.predicted_departure,
        "delay_seconds": row.delay_seconds,
        "realtime": row.realtime,
        "canceled": row.canceled,
        "trip_id": row.trip_id,
        "service_date": row.service_date,
    }
    if isinstance(row, UpcomingTrip):
        attributes.update(
            scheduled_arrival=row.scheduled_arrival,
            predicted_arrival=row.predicted_arrival,
            is_first=row.is_first,
            is_last=row.is_last,
        )
    return attributes


class GtfsDepartureSensor(GtfsSubentryEntity, SensorEntity):
    """One of a board's or trip's next departures: when, and what it is."""

    entity_description: GtfsDepartureSensorEntityDescription

    def _row(self) -> Departure | None:
        """Return the departure, or None when the board has fewer."""
        rows = self.coordinator.data.departures[self._subentry.subentry_id]
        index = self.entity_description.index
        return rows[index] if index < len(rows) else None

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return when the departure leaves, as predicted if it is."""
        row = self._row()
        return row.effective_departure if row is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return what the departure is."""
        row = self._row()
        return departure_attributes(row) if row is not None else None
