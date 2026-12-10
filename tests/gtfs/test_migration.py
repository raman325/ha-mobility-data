"""Tests for migrating on-demand service in a zone to a map circle."""

import json

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mobility_data.const import DOMAIN
from custom_components.mobility_data.gtfs.const import (
    CONF_ROUTE_IDS,
    SUBENTRY_TYPE_ON_DEMAND,
)

from . import MAIN_ST, NOW, STATIC_URL, serve_schedule, set_zone, setup_feed, url_feed

pytestmark = pytest.mark.freeze_time(NOW)

TOWN = {CONF_LATITUDE: MAIN_ST[0], CONF_LONGITUDE: MAIN_ST[1], CONF_RADIUS: 500.0}


def _service(
    subentry_id: str, zone_id: str, route_ids: list[str]
) -> ConfigSubentryDataWithId:
    """Return on-demand service following a zone, as entries before minor version 2 saved it."""
    return ConfigSubentryDataWithId(
        data={CONF_ZONE: zone_id, CONF_ROUTE_IDS: route_ids},
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_ON_DEMAND,
        title=subentry_id,
        unique_id=json.dumps([zone_id, sorted(route_ids)], separators=(",", ":")),
    )


async def test_zone_service_becomes_a_map_circle(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test service in a zone becomes a map circle at the zone's center and size.

    Its routes and title stay; its unique ID is a map circle's, with the
    routes sorted. Service in a zone that's gone stays unplaced.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 500)
    entry: MockConfigEntry = url_feed(
        _service("town", "zone.town", ["ZONE", "DEV"]),
        _service("gone", "zone.gone", []),
    )
    await setup_feed(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    town = entry.subentries["town"]
    assert town.title == "town"
    assert dict(town.data) == {**TOWN, CONF_ROUTE_IDS: ["ZONE", "DEV"]}
    assert town.unique_id == '["41.00000,-87.00000,500",["DEV","ZONE"]]'
    assert hass.states.get("sensor.town_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )

    gone = entry.subentries["gone"]
    assert dict(gone.data) == {CONF_ZONE: "zone.gone", CONF_ROUTE_IDS: []}
    assert gone.unique_id == '["zone.gone",[]]'
    issue = issue_registry.async_get_issue(DOMAIN, f"zone_circle_{entry.entry_id}_gone")
    assert issue is not None
    assert issue.translation_placeholders == {"name": "gone", "zone": "zone.gone"}


async def test_migrated_unique_id_taken_keeps_the_old_one(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service whose map circle and routes other service has keeps its ID.

    Home Assistant refuses a second subentry with a unique ID; the data
    still becomes the map circle.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 500)
    taken = '["41.00000,-87.00000,500",["DEV"]]'
    entry = url_feed(
        ConfigSubentryDataWithId(
            data={**TOWN, CONF_ROUTE_IDS: ["DEV"]},
            subentry_id="downtown",
            subentry_type=SUBENTRY_TYPE_ON_DEMAND,
            title="Downtown",
            unique_id=taken,
        ),
        _service("town", "zone.town", ["DEV"]),
    )
    await setup_feed(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    town = entry.subentries["town"]
    assert dict(town.data) == {**TOWN, CONF_ROUTE_IDS: ["DEV"]}
    assert town.unique_id == '["zone.town",["DEV"]]'
    assert entry.subentries["downtown"].unique_id == taken


async def test_zone_that_cant_be_placed_leaves_service_unplaced(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test service in a zone that exists but has no radius above 0 stays unplaced."""
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 0)
    entry = url_feed(_service("town", "zone.town", ["DEV"]))
    await setup_feed(hass, entry)
    assert entry.minor_version == 2
    town = entry.subentries["town"]
    assert dict(town.data) == {CONF_ZONE: "zone.town", CONF_ROUTE_IDS: ["DEV"]}
    assert town.unique_id == '["zone.town",["DEV"]]'
    assert hass.states.get("sensor.town_next_window").state == STATE_UNAVAILABLE
    issue = issue_registry.async_get_issue(DOMAIN, f"zone_circle_{entry.entry_id}_town")
    assert issue is not None
    assert issue.translation_placeholders == {"name": "town", "zone": "zone.town"}
