"""Coordinator polling a GBFS system."""

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, override

from aiomobilitydatabase.feeds import (
    GbfsFeedHandle,
    GbfsStation,
    GbfsSystemInfo,
    GbfsVehicle,
    GbfsVehicleType,
    MobilityFeedsError,
)

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from custom_components.mobility_data.circles import CircleKind, circle_kind
from custom_components.mobility_data.client import failure_text

from .const import SUBENTRY_TYPE_AREA, UPDATE_INTERVAL

if TYPE_CHECKING:
    from .area import AreaVehicles

_LOGGER = logging.getLogger(__name__)

type GbfsConfigEntry = ConfigEntry[GbfsCoordinator]


def entry_is_running(entry: ConfigEntry) -> bool:
    """Return whether a system is set up or setting up, not unloading or unloaded.

    Unloading removes the platforms' entities before it stops the entry's
    listeners, and a failed unload never stops them: listeners check this
    before they act.
    """
    return entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)


@dataclass(frozen=True, kw_only=True)
class GbfsData:
    """A GBFS system's stations, vehicle types and free vehicles."""

    stations: dict[str, GbfsStation]
    vehicle_types: dict[str, GbfsVehicleType]
    # Vehicles not in active rental; None while no area needs them, or when the
    # last vehicle fetch failed.
    vehicles: tuple[GbfsVehicle, ...] | None


class GbfsCoordinator(DataUpdateCoordinator[GbfsData]):
    """Fetch a GBFS system's stations, vehicle types and, for placed areas, vehicles."""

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
        self._vehicles_unavailable = False
        # Each area subentry's ranking, by subentry ID (see AreaVehicles).
        self.areas: dict[str, AreaVehicles] = {}

    @override
    async def _async_update_data(self) -> GbfsData:
        """Fetch stations and vehicle types and, for placed areas, vehicles."""
        try:
            stations = await self.feed.get_stations()
            vehicle_types = await self.feed.get_vehicle_types()
        except MobilityFeedsError as err:
            raise UpdateFailed(
                f"Error fetching GBFS data: {failure_text(err)}"
            ) from err
        vehicles = await self._async_fetch_vehicles()
        return GbfsData(
            stations={station.id: station for station in stations},
            vehicle_types={
                vehicle_type.id: vehicle_type for vehicle_type in vehicle_types
            },
            vehicles=vehicles,
        )

    async def _async_fetch_vehicles(self) -> tuple[GbfsVehicle, ...] | None:
        """Fetch the vehicles when an area needs them; None if not or on failure.

        Only a placed area needs them: an unplaced one shows nothing, and
        placing it again reloads the entry.

        A failure leaves the stations updating, so it only gets logged, once
        when the vehicles go away and once when they return.
        """
        if not any(
            subentry.subentry_type == SUBENTRY_TYPE_AREA
            and circle_kind(subentry) is not CircleKind.UNPLACED
            for subentry in self.config_entry.subentries.values()
        ):
            return None
        try:
            vehicles = tuple(await self.feed.get_vehicles())
        except MobilityFeedsError as err:
            if not self._vehicles_unavailable:
                self._vehicles_unavailable = True
                _LOGGER.info(
                    "Vehicles of %s are unavailable: %s", self.name, failure_text(err)
                )
            return None
        if self._vehicles_unavailable:
            self._vehicles_unavailable = False
            _LOGGER.info("Vehicles of %s are available again", self.name)
        return vehicles
