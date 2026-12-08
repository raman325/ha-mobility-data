"""Sensors of a GTFS feed."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, override

from aiomobilitydatabase import EntityType
from aiomobilitydatabase.feeds import (
    OnDemandWindow,
    ServiceAlert,
    StopArrival,
    UpcomingTrip,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    SUBENTRY_TYPE_NEARBY,
    SUBENTRY_TYPE_ON_DEMAND,
    SUBENTRY_TYPE_STOP,
    SUBENTRY_TYPE_TRIP,
)
from .coordinator import Departure, GtfsConfigEntry, KeptStation, subentries_of_type
from .entity import (
    GtfsFeedEntity,
    GtfsNearbyEntity,
    GtfsOnDemandEntity,
    GtfsSubentryEntity,
    nearby_rows,
    shown_headsign,
    vocabulary,
)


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

SERVICE_ALERTS = SensorEntityDescription(
    key="service_alerts", translation_key="service_alerts"
)
ACTIVE_ALERTS = SensorEntityDescription(
    key="active_alerts", translation_key="active_alerts"
)
NEAREST_STATION = SensorEntityDescription(
    key="nearest_station", translation_key="nearest_station"
)
NEXT_WINDOW = SensorEntityDescription(
    key="next_window",
    translation_key="next_window",
    device_class=SensorDeviceClass.TIMESTAMP,
)


@callback
def async_setup_sensors(
    entry: GtfsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensors of each subentry once the feed was first polled."""
    coordinator = entry.runtime_data.realtime

    @callback
    def add_entities() -> None:
        has_alerts = EntityType.SERVICE_ALERTS in coordinator.layers
        if has_alerts:
            async_add_entities([GtfsActiveAlertsSensor(coordinator, ACTIVE_ALERTS)])
        for subentry in (
            *subentries_of_type(entry, SUBENTRY_TYPE_STOP),
            *subentries_of_type(entry, SUBENTRY_TYPE_TRIP),
        ):
            entities: list[SensorEntity] = [
                GtfsDepartureSensor(coordinator, subentry, description)
                for description in DEPARTURE_SENSORS
            ]
            if has_alerts:
                entities.append(
                    GtfsServiceAlertsSensor(coordinator, subentry, SERVICE_ALERTS)
                )
            async_add_entities(entities, config_subentry_id=subentry.subentry_id)
        for subentry in subentries_of_type(entry, SUBENTRY_TYPE_NEARBY):
            nearby: list[SensorEntity] = [
                GtfsNearbyDepartureSensor(coordinator, subentry, description)
                for description in DEPARTURE_SENSORS
            ]
            nearby.append(
                GtfsNearestStationSensor(coordinator, subentry, NEAREST_STATION)
            )
            if has_alerts:
                nearby.append(
                    GtfsNearbyServiceAlertsSensor(coordinator, subentry, SERVICE_ALERTS)
                )
            async_add_entities(nearby, config_subentry_id=subentry.subentry_id)
        for subentry in subentries_of_type(entry, SUBENTRY_TYPE_ON_DEMAND):
            async_add_entities(
                [GtfsNextWindowSensor(coordinator, subentry, NEXT_WINDOW)],
                config_subentry_id=subentry.subentry_id,
            )

    coordinator.async_when_ready(add_entities)


def departure_attributes(row: Departure) -> dict[str, Any]:
    """Return the state attributes of a departure.

    Its alerts are the headers of those active when it leaves; its vehicle,
    where realtime places one, where it is and how full.
    """
    leaves = row.effective_departure or dt_util.utcnow()
    attributes: dict[str, Any] = {
        "route_id": row.route_id,
        "route_name": row.route.display_name if row.route is not None else None,
        "headsign": shown_headsign(row),
        "scheduled_departure": row.scheduled_departure,
        "predicted_departure": row.predicted_departure,
        "delay_seconds": row.delay_seconds,
        "realtime": row.realtime,
        "canceled": row.canceled,
        "trip_id": row.trip_id,
        "service_date": row.service_date,
        "alerts": [
            alert.header
            for alert in row.alerts
            if alert.header is not None and alert.is_active(leaves)
        ],
    }
    if (vehicle := row.vehicle) is not None:
        attributes.update(
            vehicle_latitude=vehicle.latitude,
            vehicle_longitude=vehicle.longitude,
            occupancy_status=vocabulary(vehicle.occupancy_status),
            current_status=vocabulary(vehicle.current_status),
        )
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


def station_attributes(kept: KeptStation) -> dict[str, Any]:
    """Return the state attributes of a nearby board's station.

    How far it is: from the tracker to its nearest stop in the board's
    circle, in whole meters.
    """
    return {
        "station_name": kept.station.name,
        "station_id": kept.station.id,
        "distance_m": round(kept.distance_m),
    }


class GtfsNearbyDepartureSensor(GtfsNearbyEntity, GtfsDepartureSensor):
    """One of a nearby board's next departures, and the station it leaves from."""

    def _station_row(self) -> tuple[StopArrival, KeptStation] | None:
        """Return the departure and its station, or None when the board has fewer."""
        rows = nearby_rows(
            self._read, self.coordinator.data.departures[self._subentry.subentry_id]
        )
        index = self.entity_description.index
        return rows[index] if index < len(rows) else None

    @override
    def _row(self) -> Departure | None:
        """Return the departure, or None when the board has fewer."""
        row = self._station_row()
        return row[0] if row is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return what the departure is, and where it leaves from."""
        if (row := self._station_row()) is None:
            return None
        departure, kept = row
        return {**departure_attributes(departure), **station_attributes(kept)}


class GtfsNearestStationSensor(GtfsNearbyEntity, SensorEntity):
    """The nearest station a nearby board keeps, and how far it is."""

    def _nearest(self) -> KeptStation | None:
        """Return the nearest station, or None without one in range."""
        stations = self._read.stations
        return stations[0] if stations else None

    @property
    @override
    def native_value(self) -> str | None:
        """Return the station's name."""
        nearest = self._nearest()
        return nearest.station.name if nearest is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the station's id and how far it is."""
        if (nearest := self._nearest()) is None:
            return None
        attributes = station_attributes(nearest)
        del attributes["station_name"]
        return attributes


def active(alerts: Iterable[ServiceAlert]) -> list[ServiceAlert]:
    """Return the alerts active now."""
    now = dt_util.utcnow()
    return [alert for alert in alerts if alert.is_active(now)]


class GtfsServiceAlertsSensor(GtfsSubentryEntity, SensorEntity):
    """How many alerts active now apply to a board or trip, and what they say."""

    _unrecorded_attributes = frozenset({"alerts"})

    def _alerts(self) -> list[ServiceAlert]:
        """Return the board's alerts active now."""
        return active(self.coordinator.data.board_alerts[self._subentry.subentry_id])

    @property
    @override
    def native_value(self) -> int | None:
        """Return how many alerts apply."""
        return len(self._alerts())

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return what each alert says."""
        return {
            "alerts": [
                {
                    "header": alert.header,
                    "effect": vocabulary(alert.effect),
                    "severity": vocabulary(alert.severity),
                    "url": alert.url,
                }
                for alert in self._alerts()
            ]
        }


class GtfsNearbyServiceAlertsSensor(GtfsNearbyEntity, GtfsServiceAlertsSensor):
    """How many alerts active now apply to a nearby board, and what they say.

    Unknown while the board keeps no station, and while it keeps other
    stations than the alerts were read for (after a move, until its poll).
    """

    @property
    def _known(self) -> bool:
        """Return if the board keeps stations and its alerts were read for them."""
        station_ids = self._read.station_ids
        return (
            bool(station_ids)
            and station_ids
            == (self.coordinator.data.nearby_station_ids[self._subentry.subentry_id])
        )

    @property
    @override
    def native_value(self) -> int | None:
        """Return how many alerts apply, None while unknown."""
        return super().native_value if self._known else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return what each alert says, None while unknown."""
        return super().extra_state_attributes if self._known else None


class GtfsActiveAlertsSensor(GtfsFeedEntity, SensorEntity):
    """How many of the feed's alerts are active now, and each in full."""

    _unrecorded_attributes = frozenset({"alerts"})

    def _alerts(self) -> list[ServiceAlert]:
        """Return the feed's alerts active now."""
        return active(self.coordinator.data.alerts or ())

    @property
    @override
    def native_value(self) -> int:
        """Return how many alerts are active."""
        return len(self._alerts())

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return each alert active now."""
        return {
            "alerts": [
                {
                    "id": alert.id,
                    "header": alert.header,
                    "description": alert.description,
                    "cause": vocabulary(alert.cause),
                    "effect": vocabulary(alert.effect),
                    "severity": vocabulary(alert.severity),
                    "url": alert.url,
                    "active_periods": [
                        {"start": start, "end": end}
                        for start, end in alert.active_periods
                    ],
                }
                for alert in self._alerts()
            ]
        }


def window_attributes(window: OnDemandWindow) -> dict[str, Any]:
    """Return the state attributes of a window of on-demand service.

    Its route, whether and how it picks up and drops off, and how to book
    each where it must be booked.
    """
    service = window.service
    attributes: dict[str, Any] = {
        "window_end": window.window_end,
        "route_id": service.route_id,
        "route_name": service.route.display_name if service.route else None,
        "pickup_type": vocabulary(service.pickup_type),
        "drop_off_type": vocabulary(service.drop_off_type),
    }
    # A rule's message is for riders booking both an on-demand pickup and
    # drop-off; its pickup or drop-off message for those booking only that.
    both_booked = (
        service.pickup_booking_rule_id is not None
        and service.drop_off_booking_rule_id is not None
    )
    for side, booking in (
        ("pickup", window.pickup_booking),
        ("drop_off", window.drop_off_booking),
    ):
        if booking is None:
            continue
        rule = booking.rule
        side_message = (
            None
            if both_booked
            else rule.pickup_message
            if side == "pickup"
            else rule.drop_off_message
        )
        attributes.update(
            {
                f"{side}_booking_earliest": booking.earliest,
                f"{side}_booking_latest": booking.latest,
                f"{side}_phone_number": rule.phone_number,
                f"{side}_booking_url": rule.booking_url,
                f"{side}_info_url": rule.info_url,
                f"{side}_message": side_message or rule.message,
            }
        )
    return attributes


class GtfsNextWindowSensor(GtfsOnDemandEntity, SensorEntity):
    """When on-demand service is next available, or was since it is now."""

    def _window(self) -> OnDemandWindow | None:
        """Return the next window, or the open one; None without any."""
        windows = self._read.windows
        return windows[0] if windows else None

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return when the window opens, or opened."""
        window = self._window()
        return window.window_start if window is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return when the window closes, its route and how to book it."""
        window = self._window()
        return window_attributes(window) if window is not None else None
