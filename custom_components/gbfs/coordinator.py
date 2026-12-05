"""Coordinator polling a GBFS system."""

from dataclasses import dataclass
import logging
from typing import override

from aiomobilitydatabase.feeds import (
    GbfsFeedHandle,
    GbfsStation,
    GbfsSystemInfo,
    GbfsVehicle,
    GbfsVehicleType,
    MobilityFeedsError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import SUBENTRY_TYPE_AREA, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type GbfsConfigEntry = ConfigEntry[GbfsCoordinator]


@dataclass(frozen=True, kw_only=True)
class GbfsData:
    """A GBFS system's stations, vehicle types and free vehicles."""

    stations: dict[str, GbfsStation]
    vehicle_types: dict[str, GbfsVehicleType]
    # Vehicles not in active rental; None while no area subentry needs them.
    vehicles: tuple[GbfsVehicle, ...] | None


class GbfsCoordinator(DataUpdateCoordinator[GbfsData]):
    """Fetch every station and the vehicle types of one GBFS system."""

    config_entry: GbfsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GbfsConfigEntry,
        feed: GbfsFeedHandle,
        system: GbfsSystemInfo,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=config_entry.title,
            update_interval=UPDATE_INTERVAL,
        )
        self.feed = feed
        self.system = system

    @override
    async def _async_update_data(self) -> GbfsData:
        """Fetch stations, vehicle types and, for areas, vehicles."""
        wants_vehicles = any(
            subentry.subentry_type == SUBENTRY_TYPE_AREA
            for subentry in self.config_entry.subentries.values()
        )
        try:
            stations = await self.feed.get_stations()
            vehicle_types = await self.feed.get_vehicle_types()
            vehicles = tuple(await self.feed.get_vehicles()) if wants_vehicles else None
        except MobilityFeedsError as err:
            raise UpdateFailed(f"Error fetching GBFS data: {err}") from err
        return GbfsData(
            stations={station.id: station for station in stations},
            vehicle_types={
                vehicle_type.id: vehicle_type for vehicle_type in vehicle_types
            },
            vehicles=vehicles,
        )
