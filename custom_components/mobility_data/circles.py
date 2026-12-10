"""Circles a subentry covers: a tracker it follows, or a spot on the map.

Areas and on-demand service could once follow a zone. A zone is usually
small (home is about 100 m), so a circle placed with one rarely held
anything. Migration to config entry minor version 2 turned each zone circle
into a map circle at the zone's center and size; one whose zone was gone,
or couldn't be placed, then is left unplaced until it's reconfigured.
"""

from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
import json
import math
from typing import Any, cast

from aiomobilitydatabase import Circle
import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ENTITY_ID_HOME,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigSubentry,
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
    STATE_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfLength,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import TrackStates, async_track_state_change_filtered
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)

from .const import DOMAIN

LOCATION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): TextSelector(),
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
    }
)

# A map circle that only picks something inside it, so needs no name.
UNNAMED_LOCATION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        ),
    }
)

TRACKER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ENTITY_ID): EntitySelector(
            EntitySelectorConfig(domain=[PERSON_DOMAIN, DEVICE_TRACKER_DOMAIN])
        ),
        probatio.Required(CONF_RADIUS): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=100000,
                step=1,
                unit_of_measurement=UnitOfLength.METERS,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
)


def without_trackers(schema: probatio.Schema, excluded: list[str]) -> probatio.Schema:
    """Return a tracker step's schema with ``excluded`` left out of its picker.

    Everything else stays: the picker's other settings, the fields with their
    markers in their order, and the schema's own settings. (``extend`` would
    move the picker last, behind a new marker.)
    """
    return probatio.Schema(
        {
            key: EntitySelector(
                cast(
                    EntitySelectorConfig,
                    {**value.config, "exclude_entities": excluded},
                )
            )
            if key == CONF_ENTITY_ID
            else value
            for key, value in schema.schema.items()
        },
        required=schema.required,
        extra=schema.extra,
    )


class CircleKind(StrEnum):
    """How a subentry places its circle.

    UNPLACED: it followed a zone, which was gone or couldn't be placed when
    migration turned zone circles into map circles, so nothing places it
    until it's reconfigured.
    """

    UNPLACED = "unplaced"
    TRACKER = "tracker"
    LOCATION = "location"


class CircleRejected(Exception):
    """Raised by a handler that can't use the circle a step placed.

    The step shows its form again, with ``error`` as the form's error.
    """

    def __init__(self, error: str) -> None:
        """Keep the error's translation key."""
        super().__init__(error)
        self.error = error


def data_circle_kind(data: Mapping[str, Any]) -> CircleKind:
    """Return how circle data places its circle, from the keys it has.

    A tracker circle stores the tracker and its radius, and a map circle its
    center and radius. Data still storing a zone is unplaced: migration
    leaves it so when the zone is gone or can't be placed (see
    :func:`zone_location_data`).
    """
    if CONF_ZONE in data:
        return CircleKind.UNPLACED
    if CONF_ENTITY_ID in data:
        return CircleKind.TRACKER
    return CircleKind.LOCATION


def circle_kind(subentry: ConfigSubentry) -> CircleKind:
    """Return how a subentry places its circle."""
    return data_circle_kind(subentry.data)


def subentry_circle(hass: HomeAssistant, subentry: ConfigSubentry) -> Circle | None:
    """Return the subentry's circle now (see :func:`data_circle`)."""
    return data_circle(hass, subentry.data)


def data_circle(hass: HomeAssistant, data: Mapping[str, Any]) -> Circle | None:
    """Return the circle that circle data places now.

    None when it's unplaced, when its tracker is gone or has no position,
    or when the radius isn't positive.
    """
    circle: Circle | None
    match data_circle_kind(data):
        case CircleKind.UNPLACED:
            circle = None
        case CircleKind.TRACKER:
            circle = _tracker_circle(hass, data[CONF_ENTITY_ID], data[CONF_RADIUS])
        case CircleKind.LOCATION:
            circle = Circle(
                latitude=data[CONF_LATITUDE],
                longitude=data[CONF_LONGITUDE],
                radius_m=data[CONF_RADIUS],
            )
    return circle if circle is not None and circle.radius_m > 0 else None


def followed_entity_id(subentry: ConfigSubentry) -> str | None:
    """Return the tracker whose state moves the subentry's circle.

    None for a map circle, which doesn't move, and for an unplaced one:
    zones are no longer followed, even one of the id it stores.
    """
    match circle_kind(subentry):
        case CircleKind.TRACKER:
            entity_id: str = subentry.data[CONF_ENTITY_ID]
            return entity_id
        case CircleKind.UNPLACED | CircleKind.LOCATION:
            return None


@callback
def async_track_circles(
    hass: HomeAssistant,
    subentries: Iterable[ConfigSubentry],
    action: Callable[[Event[EventStateChangedData]], None],
) -> CALLBACK_TYPE:
    """Call ``action`` on state changes of the entities that move the circles.

    That is each circle's tracker. A tracker that lists only the zones it's
    in is placed at one of them, so every zone is followed too. Changes that
    don't move a circle (who is in a zone, a tracker's battery) are passed
    on as well: callers compare circles.
    ``action`` must be a callback: it runs in the event loop, where a plain
    function or lambda would run in an executor thread.
    Returns the callback that stops following, which does nothing when no
    circle follows a tracker.
    """
    followed = {
        entity_id
        for subentry in subentries
        if (entity_id := followed_entity_id(subentry)) is not None
    }
    if not followed:
        return _follow_nothing
    tracked = async_track_state_change_filtered(
        hass, TrackStates(False, followed, {ZONE_DOMAIN}), action
    )
    return tracked.async_remove


@callback
def _follow_nothing() -> None:
    """Stop following, when nothing was followed."""


def _position(state: State) -> tuple[float, float] | None:
    """Return a state's latitude and longitude, or None without both.

    A coordinate that isn't a finite number (NaN or infinite) is none: it
    places nothing, and NaN never equals itself.
    """
    try:
        position = (
            float(state.attributes[EntityStateAttribute.LATITUDE]),
            float(state.attributes[EntityStateAttribute.LONGITUDE]),
        )
    except KeyError, TypeError, ValueError:
        return None
    return position if all(map(math.isfinite, position)) else None


def zone_location_data(hass: HomeAssistant, zone_id: str) -> dict[str, float] | None:
    """Return the map circle data of a zone's center and size now.

    Only migration reads zones this way, turning a zone circle into a map
    circle. None when the zone is gone, has no finite position, or has no
    radius that is a finite number above 0.
    """
    if (state := hass.states.get(zone_id)) is None or (
        position := _position(state)
    ) is None:
        return None
    try:
        radius = float(state.attributes[ZoneEntityStateAttribute.RADIUS])
    except KeyError, TypeError, ValueError:
        return None
    if not radius_is_valid(radius):
        return None
    return {
        CONF_LATITUDE: position[0],
        CONF_LONGITUDE: position[1],
        CONF_RADIUS: radius,
    }


def _tracker_circle(
    hass: HomeAssistant, entity_id: str, radius: float
) -> Circle | None:
    """Return the radius around a tracker, or None when it can't be placed.

    A tracker without coordinates, such as a router or Bluetooth scanner, or a
    person whose source is one, still lists the zones it is in. It is placed at
    the center of the first of them that exists and has coordinates: Home
    Assistant lists a scanner's own zone first, and otherwise the smallest
    zone first. A legacy scanner at home lists no zones and counts as in the
    home zone, as it does for Home Assistant's person entity.
    """
    if (state := hass.states.get(entity_id)) is None or state.state in (
        STATE_UNKNOWN,
        STATE_UNAVAILABLE,
    ):
        return None
    if (position := _position(state)) is None:
        zone_ids = state.attributes.get(DeviceTrackerEntityStateAttribute.IN_ZONES)
        if zone_ids is None and state.state == STATE_HOME:
            zone_ids = [ENTITY_ID_HOME]
        if not isinstance(zone_ids, list):
            return None
        position = next(
            (
                zone_position
                for zone_id in zone_ids
                if isinstance(zone_id, str)
                and (zone := hass.states.get(zone_id)) is not None
                and (zone_position := _position(zone)) is not None
            ),
            None,
        )
        if position is None:
            return None
    return Circle(latitude=position[0], longitude=position[1], radius_m=radius)


def tracker_unique_id(data: Mapping[str, Any]) -> str:
    """Identify a tracker area by its tracker and rounded radius."""
    return f"{data[CONF_ENTITY_ID]},{round(data[CONF_RADIUS])}"


def location_data(
    location: Mapping[str, float], default_radius: float
) -> dict[str, float]:
    """Return the data of a circle picked with the location selector.

    The selector leaves the radius out when it wasn't touched.
    """
    return {
        CONF_LATITUDE: location[CONF_LATITUDE],
        CONF_LONGITUDE: location[CONF_LONGITUDE],
        CONF_RADIUS: location.get(CONF_RADIUS, default_radius),
    }


def location_unique_id(data: Mapping[str, float]) -> str:
    """Identify a map-picked circle by its rounded center and radius."""
    return (
        f"{data[CONF_LATITUDE]:.5f},{data[CONF_LONGITUDE]:.5f},"
        f"{round(data[CONF_RADIUS])}"
    )


def circle_unique_id(data: Mapping[str, Any]) -> str:
    """Identify circle data: its tracker and radius, or its spot.

    Unplaced data keeps what identified it when it followed a zone: the
    zone's id.
    """
    match data_circle_kind(data):
        case CircleKind.UNPLACED:
            zone_id: str = data[CONF_ZONE]
            return zone_id
        case CircleKind.TRACKER:
            return tracker_unique_id(data)
        case CircleKind.LOCATION:
            return location_unique_id(data)


def on_demand_unique_id(circle: Mapping[str, Any], route_ids: Iterable[str]) -> str:
    """Identify on-demand service by its circle and its sorted routes.

    Beside :func:`circle_unique_id`, so migration can give a map circle the
    same unique ID the on-demand flow would.
    """
    return json.dumps(
        [circle_unique_id(circle), sorted(route_ids)], separators=(",", ":")
    )


def radius_is_valid(radius: float) -> bool:
    """Return whether a radius is a finite number above 0."""
    return math.isfinite(radius) and radius > 0


def unplaced_issue_id(entry: ConfigEntry, subentry: ConfigSubentry) -> str:
    """Return the ID of the issue that a subentry's circle is unplaced."""
    return f"zone_circle_{entry.entry_id}_{subentry.subentry_id}"


@callback
def async_set_unplaced_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Raise the issue of each unplaced subentry, and delete the others'.

    A subentry re-placed by reconfiguring it reloads the entry, which
    deletes its issue here. Each issue is its subentry's: removing the
    subentry or the entry deletes it.
    """
    for subentry in entry.subentries.values():
        issue_id = unplaced_issue_id(entry, subentry)
        if circle_kind(subentry) is not CircleKind.UNPLACED:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry.subentry_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="zone_circle",
            translation_placeholders={
                "name": subentry.title,
                "zone": subentry.data[CONF_ZONE],
            },
        )


class CircleSubentryFlow(ConfigSubentryFlow):
    """Steps placing a subentry's circle: a tracker or a spot on the map.

    A handler shows the tracker and location steps it offers, and
    reconfigures a circle with change_tracker or move, or an unplaced one
    with replace, which offers both. Each step ends in
    :meth:`async_circle_placed` with the circle's title, data and unique
    ID, where the handler adds or updates the subentry, or goes on to its
    next step. A handler that can't use a map circle raises
    :class:`CircleRejected` there, and the step asks again; one adding
    fields to the tracker step checks them in ``_tracker_errors``. A
    handler with steps of its own ids calls ``_async_step_location`` with
    them. One whose circle can't follow some trackers lists them in
    ``_excluded_trackers``.
    """

    # The radius a new map circle or tracker circle starts with, in meters.
    # Every handler sets it.
    default_radius: float
    # Whether a map circle is named: False when it only picks something in it,
    # whose name the subentry then takes (its title is empty).
    location_named = True
    # What the tracker step asks for: a tracker and a radius, and any more
    # fields a handler adds, which the circle's data keeps.
    tracker_schema: probatio.Schema = TRACKER_SCHEMA
    # A tracker circle's title, from the tracker's name and the rounded radius:
    # the radius tells apart circles that follow the same tracker.
    tracker_title = "{name} ({radius} m)"

    async def async_circle_placed(
        self, title: str, data: dict[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """Continue with a placed circle."""
        raise NotImplementedError

    async def async_step_replace(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask how to place an unplaced circle again: by a tracker or on the map.

        Its zone was gone, or couldn't be placed, when zone circles became
        map circles. Either step saves fresh circle data, without the zone
        (see :meth:`_async_update_placed`).
        """
        return self.async_show_menu(
            step_id="replace",
            menu_options=["tracker", "location"],
            description_placeholders={
                "name": self._get_reconfigure_subentry().title,
                "zone": self._get_reconfigure_subentry().data[CONF_ZONE],
            },
        )

    def _async_update_placed(
        self, title: str, data: Mapping[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """Save the subentry being reconfigured with its placed circle, and abort.

        Its issue that it's unplaced goes at once: the reload that would
        delete it doesn't happen while the entry can't be set up. Saving
        onto another subentry's unique ID aborts as already_configured
        first, leaving the subentry and its issue as they were.
        """
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        result = self.async_update_and_abort(
            entry, subentry, title=title, data=data, unique_id=unique_id
        )
        ir.async_delete_issue(self.hass, DOMAIN, unplaced_issue_id(entry, subentry))
        return result

    async def async_step_tracker(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a person or device tracker for the circle to follow, and a radius."""
        return await self._async_step_tracker(
            "tracker", user_input, self._new_tracker()
        )

    def _new_tracker(self) -> dict[str, Any]:
        """Return what a new tracker circle starts with: the default radius."""
        return {CONF_RADIUS: self.default_radius}

    def _tracker_errors(self, user_input: Mapping[str, Any]) -> dict[str, str]:
        """Return the errors of the fields a handler adds to the tracker step.

        Shown with the step's own errors, from the same submit. None by
        default.
        """
        return {}

    def _excluded_trackers(self) -> list[str]:
        """Return the trackers the circle can't follow.

        The tracker step leaves them out of its picker, and refuses one sent
        anyway, such as one that appeared while the step was open. None by
        default.
        """
        return []

    async def async_step_change_tracker(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Point a tracker circle at another tracker, or change its radius."""
        return await self._async_step_tracker(
            "change_tracker", user_input, self._get_reconfigure_subentry().data
        )

    async def _async_step_tracker(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        current: Mapping[str, Any],
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        excluded = self._excluded_trackers()
        if user_input is not None:
            radius: float = user_input[CONF_RADIUS]
            if not radius_is_valid(radius):
                errors[CONF_RADIUS] = "invalid_radius"
            errors.update(self._tracker_errors(user_input))
            entity_id: str = user_input[CONF_ENTITY_ID]
            # The selector checks the id's form, not that the entity exists. A
            # tracker without a position now is accepted: it may get one later.
            if entity_id in excluded:
                errors[CONF_ENTITY_ID] = "excluded_tracker"
            elif (state := self.hass.states.get(entity_id)) is None:
                errors[CONF_ENTITY_ID] = "entity_not_found"
            elif not errors:
                # The tracker, its radius and the handler's own fields.
                data = {**user_input, CONF_ENTITY_ID: entity_id, CONF_RADIUS: radius}
                # A tracker circle is never rejected: it moves. Its fields
                # were checked above, each refused with its own error.
                return await self.async_circle_placed(
                    self.tracker_title.format(name=state.name, radius=round(radius)),
                    data,
                    tracker_unique_id(data),
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                without_trackers(self.tracker_schema, excluded)
                if excluded
                else self.tracker_schema,
                user_input or current,
            ),
            errors=errors,
        )

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a spot on the map and a radius, starting at home."""
        return await self._async_step_location(
            "location", user_input, self._new_location()
        )

    def _new_location(self) -> dict[str, Any]:
        """Return where a new map circle starts: at home, the default radius."""
        return {
            CONF_LOCATION: {
                CONF_LATITUDE: self.hass.config.latitude,
                CONF_LONGITUDE: self.hass.config.longitude,
                CONF_RADIUS: self.default_radius,
            }
        }

    async def async_step_move(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the circle's new name, spot and radius."""
        subentry = self._get_reconfigure_subentry()
        return await self._async_step_location(
            "move",
            user_input,
            {
                CONF_NAME: subentry.title,
                CONF_LOCATION: {
                    CONF_LATITUDE: subentry.data[CONF_LATITUDE],
                    CONF_LONGITUDE: subentry.data[CONF_LONGITUDE],
                    CONF_RADIUS: subentry.data[CONF_RADIUS],
                },
            },
        )

    async def _async_step_location(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        current: Mapping[str, Any],
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            # A circle sent without a radius keeps the one the step started with.
            data = location_data(
                user_input[CONF_LOCATION], current[CONF_LOCATION][CONF_RADIUS]
            )
            if not radius_is_valid(data[CONF_RADIUS]):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                try:
                    return await self.async_circle_placed(
                        user_input.get(CONF_NAME, ""), data, location_unique_id(data)
                    )
                except CircleRejected as err:
                    errors["base"] = err.error
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                LOCATION_SCHEMA if self.location_named else UNNAMED_LOCATION_SCHEMA,
                user_input or current,
            ),
            errors=errors,
        )
