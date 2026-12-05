"""Config flow for the Transit (GTFS & GBFS) integration."""

from collections.abc import Iterable, Mapping
from http import HTTPStatus
import logging
import math
from typing import Any, override

from aiomobilitydatabase.feeds import (
    FeedParseError,
    GbfsStation,
    GbfsSystemInfo,
    MobilityFeedsClient,
    SourceConnectionError,
)
import probatio
from yarl import URL

from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_URL,
    CONF_ZONE,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.typing import DiscoveryInfoType
from homeassistant.util.location import distance

from .const import (
    CONF_STATION_ID,
    DEFAULT_AREA_RADIUS,
    DOMAIN,
    STATION_FILE,
    SUBENTRY_TYPE_AREA,
    SUBENTRY_TYPE_STATION,
    VEHICLE_FILES,
)
from .coordinator import GbfsConfigEntry

_LOGGER = logging.getLogger(__name__)

URL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        )
    }
)


class CannotAddSystem(Exception):
    """The URL doesn't lead to a GBFS system this integration can add."""

    def __init__(self, reason: str) -> None:
        """Keep the translation key saying why."""
        super().__init__(reason)
        self.reason = reason


async def _async_read_system(hass: HomeAssistant, url: str) -> GbfsSystemInfo:
    """Read a system's identity, requiring it to list stations or vehicles.

    A system qualifies if it lists a station file or a vehicle file, even if
    it has no stations or vehicles right now (a seasonal system). The station
    and vehicle files it lists are read (a docked system's optional vehicle
    file may be missing), so a broken feed is refused here instead of failing
    setup.
    """
    if not _is_http_url(url):
        raise CannotAddSystem("invalid_url")
    client = MobilityFeedsClient(session=async_get_clientsession(hass))
    try:
        feed = await client.get_gbfs_feed_from_url(url)
        system = await feed.get_system_info()
        files = await feed.get_file_names()
        # Each is empty when its file isn't listed. A listed file that can't be
        # read raises, except a docked system's optional vehicle file.
        await feed.get_stations()
        if VEHICLE_FILES & files:
            await feed.get_vehicles()
    except SourceConnectionError as err:
        # The library reports a rejected GBFS request (401/403) this way.
        if err.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise CannotAddSystem("authentication_required") from err
        raise CannotAddSystem("cannot_connect") from err
    except FeedParseError as err:
        raise CannotAddSystem("invalid_feed") from err
    if STATION_FILE not in files and not VEHICLE_FILES & files:
        raise CannotAddSystem("no_data")
    return system


def _system_title(system: GbfsSystemInfo, url: str, fallback: str | None = None) -> str:
    """Name a system by itself, then by what found it, then by its host."""
    return system.name or system.operator or fallback or URL(url).host or url


def _is_http_url(url: str) -> bool:
    try:
        return (parsed := URL(url)).scheme in ("http", "https") and bool(parsed.host)
    except ValueError:
        return False


class TransitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a transit feed."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovered_url = ""
        self._discovered_title = ""

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {
            SUBENTRY_TYPE_STATION: StationSubentryFlowHandler,
            SUBENTRY_TYPE_AREA: AreaSubentryFlowHandler,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a system by its auto-discovery URL."""
        return await self._async_step_url("user", user_input, None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Move the system to a new auto-discovery URL."""
        current_url: str = self._get_reconfigure_entry().data[CONF_URL]
        return await self._async_step_url("reconfigure", user_input, current_url)

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Confirm a system another integration found, such as Mobility Database."""
        url: str = discovery_info[CONF_URL]
        try:
            system = await _async_read_system(self.hass, url)
        except CannotAddSystem as err:
            return self.async_abort(reason=err.reason)
        except Exception:
            _LOGGER.exception("Unexpected exception reading a GBFS system")
            return self.async_abort(reason="unknown")
        await self.async_set_unique_id(system.system_id)
        self._abort_if_unique_id_configured()
        self._discovered_url = url
        self._discovered_title = _system_title(
            system, url, discovery_info.get(CONF_NAME)
        )
        self.context["title_placeholders"] = {"name": self._discovered_title}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a discovered system."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._discovered_title, data={CONF_URL: self._discovered_url}
            )
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"name": self._discovered_title},
        )

    async def _async_step_url(
        self, step_id: str, user_input: dict[str, Any] | None, current_url: str | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url: str = user_input[CONF_URL]
            try:
                system = await _async_read_system(self.hass, url)
            except CannotAddSystem as err:
                errors["base"] = err.reason
            except Exception:
                _LOGGER.exception("Unexpected exception reading a GBFS system")
                errors["base"] = "unknown"
            else:
                # Never yield to a pending discovery: a manual add replaces it, and
                # reconfigure checks the id itself.
                await self.async_set_unique_id(
                    system.system_id, raise_on_progress=False
                )
                if self.source == SOURCE_RECONFIGURE:
                    self._abort_if_unique_id_mismatch()
                    entry = self._get_reconfigure_entry()
                    # The update listener only exists once setup succeeded.
                    if entry.state is ConfigEntryState.LOADED:
                        return self.async_update_and_abort(
                            entry, data_updates={CONF_URL: url}
                        )
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_URL: url}
                    )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=_system_title(system, url),
                    data={CONF_URL: url},
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                URL_SCHEMA, user_input or {CONF_URL: current_url}
            ),
            errors=errors,
        )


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


ZONE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ZONE): EntitySelector(
            EntitySelectorConfig(domain=ZONE_DOMAIN)
        )
    }
)

LOCATION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): TextSelector(),
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
    }
)


def _location_data(location: Mapping[str, float]) -> dict[str, float]:
    """Return the subentry data of a map-picked area."""
    return {
        CONF_LATITUDE: location[CONF_LATITUDE],
        CONF_LONGITUDE: location[CONF_LONGITUDE],
        CONF_RADIUS: location.get(CONF_RADIUS, DEFAULT_AREA_RADIUS),
    }


def _location_unique_id(data: Mapping[str, float]) -> str:
    """Identify a map-picked area by its rounded center and radius."""
    return (
        f"{data[CONF_LATITUDE]:.5f},{data[CONF_LONGITUDE]:.5f},"
        f"{round(data[CONF_RADIUS])}"
    )


def _radius_is_valid(data: Mapping[str, float]) -> bool:
    """Return whether the radius is a finite number above 0."""
    return math.isfinite(data[CONF_RADIUS]) and data[CONF_RADIUS] > 0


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
        return self.async_show_menu(step_id="user", menu_options=["zone", "location"])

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

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a spot on the map and a radius, starting at home."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = _location_data(user_input[CONF_LOCATION])
            if not _radius_is_valid(data):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data=data,
                    unique_id=_location_unique_id(data),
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
        """Move a map-picked area, or point a zone area at another zone."""
        if CONF_ZONE in self._get_reconfigure_subentry().data:
            return await self.async_step_change_zone()
        return await self.async_step_move()

    async def async_step_move(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the area's new name, spot and radius."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = _location_data(user_input[CONF_LOCATION])
            if not _radius_is_valid(data):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                # Moving onto another area aborts as already_configured.
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_NAME],
                    data=data,
                    unique_id=_location_unique_id(data),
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
