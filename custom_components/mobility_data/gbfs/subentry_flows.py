"""Subentry flows of a GBFS system: stations and areas."""

from collections.abc import Iterable
from typing import Any

from aiomobilitydatabase.feeds import GbfsStation
import probatio

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_ZONE,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util.location import distance

from custom_components.mobility_data.zones import (
    LOCATION_SCHEMA,
    TRACKER_SCHEMA,
    ZONE_SCHEMA,
    CircleKind,
    circle_kind,
    location_data,
    location_unique_id,
    radius_is_valid,
    tracker_unique_id,
)

from .const import (
    CONF_STATION_ID,
    DEFAULT_AREA_RADIUS,
    SUBENTRY_TYPE_STATION,
    VEHICLE_FILES,
)
from .coordinator import GbfsConfigEntry


def _station_options(
    hass: HomeAssistant, stations: Iterable[GbfsStation]
) -> list[SelectOptionDict]:
    """List stations closest to home first, labelled with their distance."""
    located: list[tuple[float | None, GbfsStation]] = []
    for station in stations:
        meters = (
            None
            if station.latitude is None or station.longitude is None
            else distance(
                hass.config.latitude,
                hass.config.longitude,
                station.latitude,
                station.longitude,
            )
        )
        located.append((meters, station))
    located.sort(key=lambda item: (item[0] is None, item[0] or 0.0))
    unit = hass.config.units.length_unit
    return [
        SelectOptionDict(
            value=station.id,
            label=(
                f"{station.name or station.id} "
                f"({hass.config.units.length(meters, UnitOfLength.METERS):.1f} {unit})"
                if meters is not None
                else station.name or station.id
            ),
        )
        for meters, station in located
    ]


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
                    title=station.name or station.id,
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


class AreaSubentryFlowHandler(ConfigSubentryFlow):
    """Handle adding an area whose free-floating vehicles are counted."""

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

    async def async_step_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a zone for the area to follow."""
        errors: dict[str, str] = {}
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            # The selector checks the id's form, not that the zone exists.
            if (state := self.hass.states.get(zone_id)) is None:
                errors[CONF_ZONE] = "zone_not_found"
            else:
                return self.async_create_entry(
                    title=state.name, data={CONF_ZONE: zone_id}, unique_id=zone_id
                )
        return self.async_show_form(
            step_id="zone", data_schema=ZONE_SCHEMA, errors=errors
        )

    async def async_step_change_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Point a zone area at another zone, such as after its zone was renamed."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            if (state := self.hass.states.get(zone_id)) is None:
                errors[CONF_ZONE] = "zone_not_found"
            else:
                # Another area on the zone aborts as already_configured.
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=state.name,
                    data={CONF_ZONE: zone_id},
                    unique_id=zone_id,
                )
        return self.async_show_form(
            step_id="change_zone",
            data_schema=self.add_suggested_values_to_schema(
                ZONE_SCHEMA, user_input or subentry.data
            ),
            errors=errors,
        )

    def _tracker_area(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return a tracker area's title and data, or None after adding errors."""
        radius: float = user_input[CONF_RADIUS]
        if not radius_is_valid(radius):
            errors[CONF_RADIUS] = "invalid_radius"
        entity_id: str = user_input[CONF_ENTITY_ID]
        # The selector checks the id's form, not that the entity exists.
        if (state := self.hass.states.get(entity_id)) is None:
            errors[CONF_ENTITY_ID] = "entity_not_found"
            return None
        if errors:
            return None
        # The radius tells apart areas that follow the same tracker.
        return (
            f"{state.name} ({round(radius)} m)",
            {CONF_ENTITY_ID: entity_id, CONF_RADIUS: radius},
        )

    async def async_step_tracker(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a person or device tracker for the area to follow, and a radius."""
        errors: dict[str, str] = {}
        if user_input is not None and (area := self._tracker_area(user_input, errors)):
            title, data = area
            return self.async_create_entry(
                title=title, data=data, unique_id=tracker_unique_id(data)
            )
        return self.async_show_form(
            step_id="tracker",
            data_schema=self.add_suggested_values_to_schema(
                TRACKER_SCHEMA, user_input or {CONF_RADIUS: DEFAULT_AREA_RADIUS}
            ),
            errors=errors,
        )

    async def async_step_change_tracker(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Point a tracker area at another tracker, or change its radius."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None and (area := self._tracker_area(user_input, errors)):
            title, data = area
            # Another area on the same tracker and radius aborts as
            # already_configured.
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=title,
                data=data,
                unique_id=tracker_unique_id(data),
            )
        return self.async_show_form(
            step_id="change_tracker",
            data_schema=self.add_suggested_values_to_schema(
                TRACKER_SCHEMA, user_input or subentry.data
            ),
            errors=errors,
        )

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a spot on the map and a radius, starting at home."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = location_data(user_input[CONF_LOCATION], DEFAULT_AREA_RADIUS)
            if not radius_is_valid(data[CONF_RADIUS]):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data=data,
                    unique_id=location_unique_id(data),
                )
        return self.async_show_form(
            step_id="location",
            data_schema=self.add_suggested_values_to_schema(
                LOCATION_SCHEMA,
                user_input
                or {
                    CONF_LOCATION: {
                        CONF_LATITUDE: self.hass.config.latitude,
                        CONF_LONGITUDE: self.hass.config.longitude,
                        CONF_RADIUS: DEFAULT_AREA_RADIUS,
                    }
                },
            ),
            errors=errors,
        )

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

    async def async_step_move(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the area's new name, spot and radius."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = location_data(user_input[CONF_LOCATION], DEFAULT_AREA_RADIUS)
            if not radius_is_valid(data[CONF_RADIUS]):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                # Moving onto another area aborts as already_configured.
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_NAME],
                    data=data,
                    unique_id=location_unique_id(data),
                )
        return self.async_show_form(
            step_id="move",
            data_schema=self.add_suggested_values_to_schema(
                LOCATION_SCHEMA,
                user_input
                or {CONF_NAME: subentry.title, CONF_LOCATION: dict(subentry.data)},
            ),
            errors=errors,
        )
