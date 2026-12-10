"""Tests for migrating on-demand service in a zone to service following the zone."""

import json

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryDataWithId
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_ZONE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.gtfs.const import (
    CONF_ROUTE_IDS,
    DEFAULT_RADIUS,
    SUBENTRY_TYPE_ON_DEMAND,
)

from . import MAIN_ST, NOW, STATIC_URL, serve_schedule, set_zone, setup_feed, url_feed

pytestmark = pytest.mark.freeze_time(NOW)


def _service(
    subentry_id: str, zone_id: str, route_ids: list[str]
) -> ConfigSubentryDataWithId:
    """Return on-demand service in a zone, as entries before minor version 2 saved it."""
    return ConfigSubentryDataWithId(
        data={CONF_ZONE: zone_id, CONF_ROUTE_IDS: route_ids},
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_ON_DEMAND,
        title=subentry_id,
        unique_id=json.dumps([zone_id, sorted(route_ids)], separators=(",", ":")),
    )


async def test_zone_service_follows_the_zone_with_its_radius(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service in a zone follows the zone, with the zone's radius now.

    Its routes and title stay; its unique ID is a tracker circle's, with
    the routes sorted. Service in a zone that's gone gets the default
    radius, and is unavailable while the zone is gone.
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
    assert dict(town.data) == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: ["ZONE", "DEV"],
    }
    assert town.unique_id == '["zone.town,500",["DEV","ZONE"]]'
    assert hass.states.get("sensor.town_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )

    gone = entry.subentries["gone"]
    assert dict(gone.data) == {
        CONF_ENTITY_ID: "zone.gone",
        CONF_RADIUS: DEFAULT_RADIUS,
        CONF_ROUTE_IDS: [],
    }
    assert gone.unique_id == f'["zone.gone,{DEFAULT_RADIUS}",[]]'
    assert hass.states.get("sensor.gone_next_window").state == STATE_UNAVAILABLE


async def test_migrated_unique_id_taken_keeps_the_old_one(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service whose new unique ID other service has keeps its own.

    Home Assistant refuses a second subentry with a unique ID; the data
    still follows the zone.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 500)
    taken = '["zone.town,500",["DEV"]]'
    entry = url_feed(
        ConfigSubentryDataWithId(
            data={
                CONF_LATITUDE: MAIN_ST[0],
                CONF_LONGITUDE: MAIN_ST[1],
                CONF_RADIUS: 500,
                CONF_ROUTE_IDS: ["DEV"],
            },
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
    assert dict(town.data) == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: 500,
        CONF_ROUTE_IDS: ["DEV"],
    }
    assert town.unique_id == '["zone.town",["DEV"]]'
    assert entry.subentries["downtown"].unique_id == taken


async def test_zone_without_a_radius_gives_the_default(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test service in a zone with no radius above 0 gets the default radius.

    It is placed at the zone's center with it.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    set_zone(hass, "zone.town", MAIN_ST, 0)
    entry = url_feed(_service("town", "zone.town", ["DEV"]))
    await setup_feed(hass, entry)
    assert entry.minor_version == 2
    town = entry.subentries["town"]
    assert dict(town.data) == {
        CONF_ENTITY_ID: "zone.town",
        CONF_RADIUS: DEFAULT_RADIUS,
        CONF_ROUTE_IDS: ["DEV"],
    }
    assert town.unique_id == f'["zone.town,{DEFAULT_RADIUS}",["DEV"]]'
    assert hass.states.get("sensor.town_next_window").state == (
        "2026-12-07T14:05:00+00:00"
    )
