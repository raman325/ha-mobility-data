"""Tests for the tracker-or-map circle helpers."""

from types import MappingProxyType
from typing import Any

from aiomobilitydatabase import Circle
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigSubentry,
    ConfigSubentryDataWithId,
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
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
)

from custom_components.mobility_data.circles import (
    TRACKER_SCHEMA,
    CircleKind,
    CircleSubentryFlow,
    async_track_circles,
    circle_kind,
    circle_moves,
    followed_entity_id,
    location_data,
    location_unique_id,
    on_demand_unique_id,
    radius_is_valid,
    subentry_circle,
    tracker_unique_id,
    without_trackers,
    zone_location_data,
    zone_radius,
)
from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gbfs.const import SUBENTRY_TYPE_AREA

HOME = Circle(latitude=40.7, longitude=-74.0, radius_m=500)


def _subentry(data: dict[str, Any]) -> ConfigSubentry:
    return ConfigSubentry(
        data=MappingProxyType(data),
        subentry_type=SUBENTRY_TYPE_AREA,
        title="Area",
        unique_id="area",
    )


async def test_location_subentry_circle(hass: HomeAssistant) -> None:
    """Test a location area is the circle it stores."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == HOME


async def test_location_area_without_a_radius(hass: HomeAssistant) -> None:
    """Test a stored circle with no positive radius is no circle."""
    subentry = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 0})
    assert subentry_circle(hass, subentry) is None


WORK_ZONE = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ZoneEntityStateAttribute.RADIUS: 100,
}


async def test_zone_tracker_circle(hass: HomeAssistant) -> None:
    """Test a circle following a zone is at its center, with the radius picked."""
    hass.states.async_set("zone.work", "2", WORK_ZONE)
    subentry = _subentry({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) == HOME


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="zone_removed"),
        pytest.param({ZoneEntityStateAttribute.RADIUS: 100}, id="no_position"),
        pytest.param(
            {
                EntityStateAttribute.LATITUDE: float("nan"),
                EntityStateAttribute.LONGITUDE: -74.0,
            },
            id="nan_latitude",
        ),
    ],
)
async def test_zone_tracker_without_a_position(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a circle following a zone that is gone or has no position has none."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    subentry = _subentry({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) is None


INCOMPLETE_ZONES = [
    pytest.param(None, id="zone_removed"),
    pytest.param(
        {EntityStateAttribute.LATITUDE: 40.7, EntityStateAttribute.LONGITUDE: -74.0},
        id="no_radius",
    ),
    pytest.param(
        {**WORK_ZONE, ZoneEntityStateAttribute.RADIUS: None}, id="none_radius"
    ),
    pytest.param({**WORK_ZONE, ZoneEntityStateAttribute.RADIUS: 0}, id="zero_radius"),
    pytest.param(
        {**WORK_ZONE, ZoneEntityStateAttribute.RADIUS: float("nan")}, id="nan_radius"
    ),
]


async def test_zone_radius(hass: HomeAssistant) -> None:
    """Test a zone's radius is read from its state."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    assert zone_radius(hass, "zone.work") == 100


@pytest.mark.parametrize("attributes", INCOMPLETE_ZONES)
async def test_zone_without_a_radius(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a zone that is gone, or has no radius above 0, has none."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    assert zone_radius(hass, "zone.work") is None
    if (state := hass.states.get("zone.work")) is not None:
        assert zone_location_data(state) is None


async def test_zone_location_data(hass: HomeAssistant) -> None:
    """Test a zone gives a map circle at its center and radius now."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    assert zone_location_data(hass.states.get("zone.work")) == {
        CONF_LATITUDE: 40.7,
        CONF_LONGITUDE: -74.0,
        CONF_RADIUS: 100,
    }


async def test_zone_location_data_without_a_position(hass: HomeAssistant) -> None:
    """Test a zone without a position gives no map circle."""
    hass.states.async_set("zone.work", "0", {ZoneEntityStateAttribute.RADIUS: 100})
    assert zone_location_data(hass.states.get("zone.work")) is None


def test_location_data_defaults_the_radius() -> None:
    """Test a location without a radius gets the default one."""
    assert location_data({CONF_LATITUDE: 1.0, CONF_LONGITUDE: 2.0}, 750) == {
        CONF_LATITUDE: 1.0,
        CONF_LONGITUDE: 2.0,
        CONF_RADIUS: 750,
    }


def test_location_unique_id_rounds() -> None:
    """Test a map circle is identified by its rounded center and radius."""
    data = {CONF_LATITUDE: 40.7000004, CONF_LONGITUDE: -74.0, CONF_RADIUS: 499.6}
    assert location_unique_id(data) == "40.70000,-74.00000,500"


@pytest.mark.parametrize(
    ("radius", "valid"),
    [
        (1.0, True),
        (0.0, False),
        (-5.0, False),
        (float("nan"), False),
        (float("inf"), False),
    ],
)
def test_radius_is_valid(radius: float, valid: bool) -> None:
    """Test only a finite radius above 0 is valid."""
    assert radius_is_valid(radius) is valid


async def test_tracker_circle(hass: HomeAssistant) -> None:
    """Test a tracker area is the stored radius around the tracker."""
    hass.states.async_set(
        "person.alex",
        "not_home",
        {EntityStateAttribute.LATITUDE: 40.7, EntityStateAttribute.LONGITUDE: -74.0},
    )
    subentry = _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) == HOME


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(None, id="tracker_removed"),
        pytest.param({}, id="no_position"),
        pytest.param({EntityStateAttribute.LATITUDE: 40.7}, id="no_longitude"),
        pytest.param(
            {EntityStateAttribute.LATITUDE: None, EntityStateAttribute.LONGITUDE: None},
            id="none_position",
        ),
    ],
)
async def test_tracker_without_a_position(
    hass: HomeAssistant, attributes: dict[str, Any] | None
) -> None:
    """Test a missing tracker, or one without a position, has no circle."""
    if attributes is not None:
        hass.states.async_set("device_tracker.phone", "not_home", attributes)
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500.0})
    assert subentry_circle(hass, subentry) is None


def test_followed_entity_id() -> None:
    """Test the tracker or zone whose state moves the circle."""
    assert (
        followed_entity_id(_subentry({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500}))
        == "zone.work"
    )
    assert (
        followed_entity_id(
            _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0})
        )
        == "person.alex"
    )
    assert (
        followed_entity_id(
            _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
        )
        is None
    )


def test_tracker_unique_id_rounds() -> None:
    """Test a tracker area is identified by the tracker and its rounded radius."""
    data = {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 499.6}
    assert tracker_unique_id(data) == "person.alex,500"


IN_ZONES = DeviceTrackerEntityStateAttribute.IN_ZONES


def _set_zone(hass: HomeAssistant, zone_id: str, latitude: float) -> None:
    hass.states.async_set(
        zone_id,
        "0",
        {
            EntityStateAttribute.LATITUDE: latitude,
            EntityStateAttribute.LONGITUDE: -74.0,
            ZoneEntityStateAttribute.RADIUS: 100,
        },
    )


async def test_scanner_at_home_is_placed_at_home(hass: HomeAssistant) -> None:
    """Test a scanner without coordinates is placed at the zone it's in."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set("device_tracker.phone", "home", {IN_ZONES: ["zone.home"]})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == HOME


async def test_person_on_a_connection_tracker(hass: HomeAssistant) -> None:
    """Test a person whose source is a connection tracker is placed at its zone."""
    _set_zone(hass, "zone.work", 40.72)
    _set_zone(hass, "zone.campus", 40.8)
    hass.states.async_set(
        "person.alex", "Work", {IN_ZONES: ["zone.work", "zone.campus"]}
    )
    subentry = _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 300})
    assert subentry_circle(hass, subentry) == Circle(
        latitude=40.72, longitude=-74.0, radius_m=300
    )


@pytest.mark.parametrize(
    ("in_zones", "expected"),
    [
        pytest.param(
            ["zone.gone", "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="falls_to_next",
        ),
        pytest.param(
            ["zone.empty", "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="skips_zone_without_position",
        ),
        pytest.param(
            [None, "zone.work"],
            Circle(latitude=40.72, longitude=-74.0, radius_m=500),
            id="skips_malformed_entry",
        ),
        pytest.param(["zone.gone"], None, id="none_left"),
        pytest.param([], None, id="not_home"),
        pytest.param("zone.work", None, id="not_a_list"),
    ],
)
async def test_tracker_placed_at_first_listed_zone(
    hass: HomeAssistant, in_zones: Any, expected: Circle | None
) -> None:
    """Test listed zones that are gone, unplaced or malformed are skipped."""
    _set_zone(hass, "zone.work", 40.72)
    hass.states.async_set("zone.empty", "0", {})
    hass.states.async_set("device_tracker.phone", "home", {IN_ZONES: in_zones})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == expected


@pytest.mark.parametrize("state", [STATE_UNKNOWN, STATE_UNAVAILABLE])
async def test_tracker_unknown_or_unavailable(hass: HomeAssistant, state: str) -> None:
    """Test a tracker that is unknown or unavailable has no circle."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set(
        "device_tracker.phone",
        state,
        {
            EntityStateAttribute.LATITUDE: 40.7,
            EntityStateAttribute.LONGITUDE: -74.0,
            IN_ZONES: ["zone.home"],
        },
    )
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) is None


@pytest.mark.parametrize(
    ("state", "attributes", "placed"),
    [
        pytest.param("home", {}, True, id="legacy_home"),
        pytest.param("not_home", {}, False, id="legacy_away"),
        pytest.param("home", {IN_ZONES: []}, False, id="modern_empty_zones"),
        pytest.param("not_home", {IN_ZONES: []}, False, id="modern_away"),
    ],
)
async def test_legacy_scanner_at_home(
    hass: HomeAssistant, state: str, attributes: dict[str, Any], placed: bool
) -> None:
    """Test a scanner that lists no zones is home only when it says so."""
    _set_zone(hass, "zone.home", 40.7)
    hass.states.async_set("device_tracker.old", state, attributes)
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.old", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) == (HOME if placed else None)


async def test_legacy_scanner_at_home_without_home_zone(hass: HomeAssistant) -> None:
    """Test a legacy scanner at home has no circle while there is no home zone."""
    hass.states.async_set("device_tracker.old", "home", {})
    subentry = _subentry({CONF_ENTITY_ID: "device_tracker.old", CONF_RADIUS: 500})
    assert subentry_circle(hass, subentry) is None


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        pytest.param(
            {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500.0},
            CircleKind.TRACKER,
            id="zone",
        ),
        pytest.param(
            {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500.0},
            CircleKind.TRACKER,
            id="tracker",
        ),
        pytest.param(
            {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500},
            CircleKind.LOCATION,
            id="location",
        ),
        pytest.param(
            {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500.0, "route_ids": ["R1"]},
            CircleKind.TRACKER,
            id="tracker_with_more_data",
        ),
    ],
)
def test_circle_kind(data: dict[str, Any], kind: CircleKind) -> None:
    """Test how a subentry places its circle is told by the keys its data has."""
    assert circle_kind(_subentry(data)) is kind


@pytest.mark.parametrize(
    ("data", "moves"),
    [
        pytest.param(
            {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}, True, id="person"
        ),
        pytest.param(
            {CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 500},
            True,
            id="device_tracker",
        ),
        pytest.param({CONF_ENTITY_ID: "zone.home", CONF_RADIUS: 500}, False, id="zone"),
        pytest.param(
            {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500},
            False,
            id="location",
        ),
    ],
)
def test_circle_moves(data: dict[str, Any], moves: bool) -> None:
    """Test only a circle following a person or device tracker moves."""
    assert circle_moves(data) is moves


@pytest.mark.parametrize(
    ("data", "unique_id"),
    [
        pytest.param(
            {CONF_ENTITY_ID: "zone.home", CONF_RADIUS: 499.6},
            '["zone.home,500",["R1","R2"]]',
            id="tracker",
        ),
        pytest.param(
            {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500},
            '["40.70000,-74.00000,500",["R1","R2"]]',
            id="location",
        ),
    ],
)
def test_on_demand_unique_id(data: dict[str, Any], unique_id: str) -> None:
    """Test on-demand service is identified by its circle and sorted routes."""
    assert on_demand_unique_id(data, ["R2", "R1"]) == unique_id


class _BoardFlow(CircleSubentryFlow):
    """Places a circle, then goes on to pick a stop in it, as a board's flow does."""

    default_radius = 1000

    def __init__(self) -> None:
        """Record each placed circle."""
        self.placed: list[tuple[str, dict[str, Any], str]] = []

    async def async_circle_placed(
        self, title: str, data: dict[str, Any], unique_id: str
    ) -> SubentryFlowResult:
        """Record the circle and ask for the next step."""
        self.placed.append((title, data, unique_id))
        return self.async_show_form(step_id="stop")


def _board_flow(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    subentry_id: str | None = None,
) -> _BoardFlow:
    """Return the flow as the subentry flow manager would start it."""
    flow = _BoardFlow()
    flow.hass = hass
    flow.handler = (entry.entry_id, "board")
    flow.flow_id = "board_flow"
    flow.context = (
        {"source": SOURCE_USER}
        if subentry_id is None
        else {"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id}
    )
    return flow


def _entry(hass: HomeAssistant, data: dict[str, Any] | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        subentries_data=[]
        if data is None
        else [
            ConfigSubentryDataWithId(
                data=data,
                subentry_id="board_a",
                subentry_type="board",
                title="Board",
                unique_id="board",
            )
        ],
    )
    entry.add_to_hass(hass)
    return entry


async def test_circle_steps_start_at_the_handlers_radius(hass: HomeAssistant) -> None:
    """Test a new map or tracker circle starts at the handler's own radius."""
    flow = _board_flow(hass, _entry(hass))
    result = await flow.async_step_location()
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == {
        CONF_LATITUDE: 40.7,
        CONF_LONGITUDE: -74.0,
        CONF_RADIUS: 1000,
    }
    result = await flow.async_step_tracker()
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_RADIUS) == 1000


async def test_placed_circle_continues_to_the_handlers_next_step(
    hass: HomeAssistant,
) -> None:
    """Test each step hands its circle to the handler, which goes on.

    A zone searched places a map circle at its center and radius now; a
    zone followed is a tracker circle with the radius picked. A map circle
    submitted without a radius gets the handler's.
    """
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    hass.states.async_set("person.alex", "not_home", {})
    flow = _board_flow(hass, _entry(hass))
    for result in (
        await flow._async_step_zone("zone", {CONF_ZONE: "zone.work"}),
        await flow.async_step_tracker(
            {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 300}
        ),
        await flow.async_step_tracker({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 800}),
        await flow.async_step_location(
            {
                CONF_NAME: "Office",
                CONF_LOCATION: {CONF_LATITUDE: 40.71, CONF_LONGITUDE: -74.01},
            }
        ),
    ):
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "stop"
    assert flow.placed == [
        (
            "work",
            {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 100},
            "40.70000,-74.00000,100",
        ),
        (
            "alex (300 m)",
            {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 300},
            "person.alex,300",
        ),
        (
            "work (800 m)",
            {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 800},
            "zone.work,800",
        ),
        (
            "Office",
            {CONF_LATITUDE: 40.71, CONF_LONGITUDE: -74.01, CONF_RADIUS: 1000},
            "40.71000,-74.01000,1000",
        ),
    ]


@pytest.mark.parametrize(
    ("attributes", "error"),
    [
        pytest.param(None, "zone_not_found", id="zone_not_found"),
        pytest.param(
            {ZoneEntityStateAttribute.RADIUS: 100}, "zone_unplaceable", id="no_position"
        ),
        pytest.param(
            {**WORK_ZONE, ZoneEntityStateAttribute.RADIUS: 0},
            "zone_unplaceable",
            id="zero_radius",
        ),
    ],
)
async def test_zone_searched_must_be_placeable(
    hass: HomeAssistant, attributes: dict[str, Any] | None, error: str
) -> None:
    """Test a zone that is gone, or has no position or radius, is refused."""
    if attributes is not None:
        hass.states.async_set("zone.work", "0", attributes)
    flow = _board_flow(hass, _entry(hass))
    result = await flow._async_step_zone("zone", {CONF_ZONE: "zone.work"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zone"
    assert result["errors"] == {CONF_ZONE: error}
    assert flow.placed == []


def test_tracker_step_offers_zones() -> None:
    """Test the tracker step's picker offers people, device trackers and zones."""
    config = TRACKER_SCHEMA.schema[CONF_ENTITY_ID].config
    assert config["domain"] == [PERSON_DOMAIN, DEVICE_TRACKER_DOMAIN, ZONE_DOMAIN]


_PERSON = probatio.Required(CONF_ENTITY_ID)
_RADIUS = probatio.Required(CONF_RADIUS)
# A tracker step following only people.
_PERSON_SCHEMA = probatio.Schema(
    {
        _PERSON: EntitySelector(EntitySelectorConfig(domain=PERSON_DOMAIN)),
        _RADIUS: NumberSelector(),
    },
    required=True,
    extra=probatio.ALLOW_EXTRA,
)


def test_without_trackers_keeps_the_rest_of_the_schema() -> None:
    """Test leaving trackers out of a picker changes nothing else.

    Not the picker's other settings, nor the fields, their markers and
    order, nor the schema's own settings.
    """
    schema = without_trackers(_PERSON_SCHEMA, ["person.bot"])
    assert schema.required is True
    assert schema.extra == probatio.ALLOW_EXTRA
    person, radius = schema.schema
    assert person is _PERSON
    assert radius is _RADIUS
    assert schema.schema[person].config["domain"] == [PERSON_DOMAIN]
    assert schema.schema[person].config["exclude_entities"] == ["person.bot"]
    assert schema.schema[radius] is _PERSON_SCHEMA.schema[_RADIUS]
    assert "exclude_entities" not in _PERSON_SCHEMA.schema[_PERSON].config


class _PersonFlow(_BoardFlow):
    """Follows only people, and never the bot."""

    tracker_schema = _PERSON_SCHEMA

    def _excluded_trackers(self) -> list[str]:
        """Leave out the bot."""
        return ["person.bot"]


async def test_excluded_trackers_keep_the_handlers_picker(
    hass: HomeAssistant,
) -> None:
    """Test the tracker step leaves out the handler's excluded trackers.

    Its picker stays as narrow as the handler made it. A left-out tracker
    sent anyway is refused.
    """
    hass.states.async_set("person.bot", "not_home", {})
    flow = _PersonFlow()
    flow.hass = hass
    flow.handler = (_entry(hass).entry_id, "board")
    flow.flow_id = "board_flow"
    flow.context = {"source": SOURCE_USER}
    result = await flow.async_step_tracker()
    config = result["data_schema"].schema[CONF_ENTITY_ID].config
    assert config["domain"] == [PERSON_DOMAIN]
    assert config["exclude_entities"] == ["person.bot"]

    result = await flow.async_step_tracker(
        {CONF_ENTITY_ID: "person.bot", CONF_RADIUS: 300}
    )
    assert result["errors"] == {CONF_ENTITY_ID: "excluded_tracker"}
    assert flow.placed == []


async def test_move_starts_from_the_circle_alone(hass: HomeAssistant) -> None:
    """Test moving a map circle suggests its spot, not the rest of its data."""
    entry = _entry(
        hass,
        {
            CONF_LATITUDE: 40.71,
            CONF_LONGITUDE: -74.01,
            CONF_RADIUS: 250,
            "stop_ids": ["S1"],
        },
    )
    flow = _board_flow(hass, entry, "board_a")
    result = await flow.async_step_move()
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_NAME) == (
        "Board"
    )
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == {
        CONF_LATITUDE: 40.71,
        CONF_LONGITUDE: -74.01,
        CONF_RADIUS: 250,
    }


async def test_track_circles_follows_zones_and_trackers(hass: HomeAssistant) -> None:
    """Test a circle follows its tracker or zone, and every zone."""
    calls: list[str] = []

    @callback
    def record(event: Event[EventStateChangedData]) -> None:
        calls.append(event.data["entity_id"])

    zone = _subentry({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500})
    unsub = async_track_circles(hass, [zone], record)
    hass.states.async_set("zone.work", "0")
    hass.states.async_set("zone.other", "0")
    hass.states.async_set("person.alex", "home")
    await hass.async_block_till_done()
    assert calls == ["zone.work", "zone.other"]
    unsub()

    calls.clear()
    tracker = _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500})
    unsub = async_track_circles(hass, [tracker], record)
    hass.states.async_set("zone.other", "1")
    hass.states.async_set("person.alex", "not_home")
    hass.states.async_set("person.sam", "home")
    await hass.async_block_till_done()
    assert calls == ["zone.other", "person.alex"]

    unsub()
    hass.states.async_set("person.alex", "home")
    await hass.async_block_till_done()
    assert calls == ["zone.other", "person.alex"]


async def test_track_circles_without_anything_to_follow(hass: HomeAssistant) -> None:
    """Test map circles follow nothing, and stopping that does nothing."""
    calls: list[Event[EventStateChangedData]] = []
    location = _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500})
    unsub = async_track_circles(hass, [location], calls.append)
    hass.states.async_set("zone.work", "0")
    await hass.async_block_till_done()
    assert calls == []
    unsub()


async def test_track_circles_mixed_list(hass: HomeAssistant) -> None:
    """Test circles following a zone, a tracker or nothing are followed together."""
    calls: list[str] = []

    @callback
    def record(event: Event[EventStateChangedData]) -> None:
        calls.append(event.data["entity_id"])

    circles = [
        _subentry({CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500}),
        _subentry({CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 500}),
        _subentry({CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}),
    ]
    unsub = async_track_circles(hass, circles, record)
    hass.states.async_set("zone.work", "0")
    hass.states.async_set("zone.other", "0")
    hass.states.async_set("person.alex", "home")
    hass.states.async_set("person.sam", "home")
    await hass.async_block_till_done()
    assert calls == ["zone.work", "zone.other", "person.alex"]
    unsub()
