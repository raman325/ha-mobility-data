"""Tests for the entity icons."""

import json
from pathlib import Path

from custom_components.mobility_data.gbfs.geo_location import (
    GROUP_EVENTS,
    VEHICLE_EVENT,
)
from custom_components.mobility_data.gbfs.sensor import GROUPS, VEHICLE_GROUP_KEYS

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "mobility_data"


def _load(name: str) -> dict[str, dict[str, dict[str, dict[str, object]]]]:
    return json.loads((INTEGRATION / name).read_text(encoding="utf-8"))


def test_every_entity_has_an_icon() -> None:
    """Test icons.json names an icon for exactly the registered entities translated.

    Map events aren't in the entity registry, which is how icons.json icons
    reach the frontend: they set their icons in code (see the test below).
    """
    icons = _load("icons.json")
    strings = _load("translations/en.json")

    def keys(entities: dict[str, dict[str, object]]) -> set[tuple[str, str]]:
        return {
            (platform, key)
            for platform, by_key in entities.items()
            for key in by_key
            if platform != "geo_location"
        }

    assert keys(icons["entity"]) == keys(strings["entity"])


def test_map_events_match_the_sensor_groups() -> None:
    """Test each vehicle group has a translated event name and its sensors' icon."""
    icons = _load("icons.json")["entity"]["sensor"]
    strings = _load("translations/en.json")["entity"]
    assert set(GROUP_EVENTS) == set(GROUPS)
    assert set(VEHICLE_GROUP_KEYS) == set(GROUPS)
    # Named by each group's singular key.
    assert {group: key for group, (key, _icon) in GROUP_EVENTS.items()} == (
        VEHICLE_GROUP_KEYS
    )
    assert {group: icon for group, (_key, icon) in GROUP_EVENTS.items()} == {
        group: icons[group]["default"] for group in GROUPS
    }
    assert {key for key, _icon in [*GROUP_EVENTS.values(), VEHICLE_EVENT]} == set(
        strings["geo_location"]
    )
