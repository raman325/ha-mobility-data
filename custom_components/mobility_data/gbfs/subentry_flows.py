"""Subentry flows of a GBFS system: stations and areas."""

from collections.abc import Iterable
from typing import Any

from aiomobilitydatabase.feeds import GbfsStation
import probatio

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util.location import distance

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.zones import (
    CircleKind,
    CircleSubentryFlow,
    circle_kind,
)

from .const import (
    CLOSEST_VEHICLE_KEYS,
    CONF_SHOW_ON_MAP,
    CONF_STATION_ID,
    DEFAULT_AREA_RADIUS,
    SUBENTRY_TYPE_STATION,
    VEHICLE_FILES,
)
from .coordinator import GbfsConfigEntry
from .labels import bearing, compass_point, station_label, station_title


def _station_options(
    hass: HomeAssistant, stations: Iterable[GbfsStation]
) -> list[SelectOptionDict]:
    """List stations closest to home first, labelled so codes can be told apart.

    Each label has the station's short address and its distance and
    compass direction from home; a station at home has no direction.
    """
    home = (hass.config.latitude, hass.config.longitude)
    located: list[tuple[float | None, float | None, GbfsStation]] = []
    for station in stations:
        if station.latitude is None or station.longitude is None:
            located.append((None, None, station))
            continue
        located.append(
            (
                distance(*home, station.latitude, station.longitude),
                bearing(*home, station.latitude, station.longitude),
                station,
            )
        )
    located.sort(key=lambda item: (item[0] is None, item[0] or 0.0))
    units = hass.config.units
    options: list[SelectOptionDict] = []
    for meters, degrees, station in located:
        if meters is None or degrees is None:
            label = station_label(station, None, None)
        else:
            shown = f"{units.length(meters, UnitOfLength.METERS):.1f}"
            label = station_label(
                station,
                f"{shown} {units.length_unit}",
                # At home the bearing means nothing (it would read N).
                None if shown == "0.0" else compass_point(degrees),
            )
        options.append(SelectOptionDict(value=station.id, label=label))
    return options


@callback
def _closest_vehicle_trackers(hass: HomeAssistant) -> list[str]:
    """Return the closest-vehicle trackers of every area, disabled ones too."""
    return sorted(
        entity.entity_id
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN
        and entity.domain == DEVICE_TRACKER_DOMAIN
        and entity.translation_key in CLOSEST_VEHICLE_KEYS
    )


class StationSubentryFlowHandler(ConfigSubentryFlow):
    """Handle adding a station of a GBFS system."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a station."""
        entry: GbfsConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        coordinator = entry.runtime_data
        # Without subentries nothing listens, so the coordinator isn't polling.
        await coordinator.async_refresh()
        if not coordinator.last_update_success:
            return self.async_abort(reason="cannot_connect")
        stations = coordinator.data.stations
        if not stations:
            return self.async_abort(reason="no_stations")
        errors: dict[str, str] = {}
        if user_input is not None:
            if (station := stations.get(user_input[CONF_STATION_ID])) is None:
                errors["base"] = "station_not_found"
            else:
                return self.async_create_entry(
                    title=station_title(station),
                    data={CONF_STATION_ID: station.id},
                    unique_id=station.id,
                )
        added = {
            subentry.unique_id
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_STATION
        }
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_STATION_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=_station_options(
                                self.hass,
                                (
                                    station
                                    for station in stations.values()
                                    if station.id not in added
                                ),
                            ),
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )


class AreaSubentryFlowHandler(CircleSubentryFlow):
    """Handle adding an area whose free-floating vehicles are counted."""

    default_radius = DEFAULT_AREA_RADIUS
    # The area a placement step placed: its title, data and unique ID.
    _placed: tuple[str, dict[str, Any], str] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Check the system publishes vehicles, then ask how to place the area."""
        entry: GbfsConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")
        # Once the feed exists, a source failure doesn't make this raise.
        if not VEHICLE_FILES & await entry.runtime_data.feed.get_file_names():
            return self.async_abort(reason="no_vehicles")
        return self.async_show_menu(
            step_id="user", menu_options=["zone", "tracker", "location"]
        )

    def _excluded_trackers(self) -> list[str]:
        """Return the areas' closest-vehicle trackers, which an area can't follow.

        An area following one can end up placed by its own vehicles, or by
        another area's that it places in turn, and stay unavailable.
        """
        return _closest_vehicle_trackers(self.hass)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Move a map-picked area, or point a zone or tracker area elsewhere."""
        match circle_kind(self._get_reconfigure_subentry()):
            case CircleKind.ZONE:
                return await self.async_step_change_zone()
            case CircleKind.TRACKER:
                return await self.async_step_change_tracker()
            case CircleKind.LOCATION:
                return await self.async_step_move()

    async def async_circle_placed(
        self, title: str, data: dict[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """Keep the placed area, then ask whether to show its vehicles on the map.

        As Home Assistant itself does when saving it, but before the question,
        this aborts as already_configured when the area takes a new unique ID
        that another subentry (another area's zone, tracker and radius, or
        circle) already has. An area keeping its own unique ID isn't checked.
        """
        unchanged = (
            self.source == SOURCE_RECONFIGURE
            and unique_id == self._get_reconfigure_subentry().unique_id
        )
        if not unchanged and any(
            subentry.unique_id == unique_id
            for subentry in self._get_entry().subentries.values()
        ):
            return self.async_abort(reason="already_configured")
        self._placed = (title, data, unique_id)
        return await self.async_step_map()

    async def async_step_map(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask whether to show the area's vehicles on the map, then save the area."""
        assert self._placed is not None
        title, data, unique_id = self._placed
        if user_input is not None:
            data = {**data, CONF_SHOW_ON_MAP: user_input[CONF_SHOW_ON_MAP]}
            if self.source == SOURCE_RECONFIGURE:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    title=title,
                    data=data,
                    unique_id=unique_id,
                )
            return self.async_create_entry(title=title, data=data, unique_id=unique_id)
        shown: bool = self.source == SOURCE_RECONFIGURE and bool(
            self._get_reconfigure_subentry().data.get(CONF_SHOW_ON_MAP, False)
        )
        return self.async_show_form(
            step_id="map",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_SHOW_ON_MAP, default=shown): BooleanSelector()}
            ),
        )
