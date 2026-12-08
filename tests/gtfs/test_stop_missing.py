"""Tests for boards and trips whose stops leave the schedule."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, get_fixture_path
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mobility_data.const import DOMAIN

from . import (
    NOW,
    STATIC_URL,
    gtfs_zip,
    serve_schedule,
    setup_feed,
    stop_board,
    trip,
    url_feed,
)

pytestmark = pytest.mark.freeze_time(NOW)

DEPOT_BOARD = stop_board("depot", "Depot", ["S2"])
MAIN_ST_BOARD = stop_board("main_st", "Main St", ["S1"])
TO_DEPOT = trip("to_depot", ("Main St", ["S1"]), ("Depot", ["S2"]))


def _without_depot() -> bytes:
    """Return the fixture feed without the Depot stop (S2) and its calls."""
    path = get_fixture_path("gtfs/flex", DOMAIN)
    stops = (path / "stops.txt").read_text().splitlines(keepends=True)
    stop_times = (path / "stop_times.txt").read_text().splitlines(keepends=True)
    return gtfs_zip(
        {
            "stops.txt": "".join(line for line in stops if not line.startswith("S2,")),
            "stop_times.txt": "".join(
                line for line in stop_times if ",S2," not in line
            ),
        }
    )


async def _next_day(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    body: bytes,
    etag: str,
) -> None:
    """Publish a new dataset and let the daily schedule check find it."""
    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL, body, etag=etag)
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_stop_missing(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a board or trip whose stops leave the schedule raises an issue.

    Its entities are unavailable until the stops return. A trip is missing
    when either end is.
    """
    serve_schedule(aioclient_mock, STATIC_URL, etag='"v1"')
    entry = url_feed(DEPOT_BOARD, MAIN_ST_BOARD, TO_DEPOT)
    await setup_feed(hass, entry)
    assert hass.states.get("sensor.depot_next_departure").state != STATE_UNAVAILABLE

    await _next_day(hass, aioclient_mock, freezer, _without_depot(), '"v2"')
    for subentry_id, entity_id, name in (
        ("depot", "sensor.depot_next_departure", "Depot"),
        ("to_depot", "sensor.main_st_depot_next_departure", "Main St → Depot"),
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
        issue = issue_registry.async_get_issue(
            DOMAIN, f"stop_missing_{entry.entry_id}_{subentry_id}"
        )
        assert issue.severity is ir.IssueSeverity.WARNING
        assert not issue.is_fixable
        assert issue.translation_placeholders == {"name": name, "feed": "Flex Transit"}
    assert hass.states.get("sensor.main_st_next_departure").state != STATE_UNAVAILABLE
    assert not issue_registry.async_get_issue(
        DOMAIN, f"stop_missing_{entry.entry_id}_main_st"
    )

    await _next_day(hass, aioclient_mock, freezer, gtfs_zip(), '"v3"')
    assert hass.states.get("sensor.depot_next_departure").state != STATE_UNAVAILABLE
    assert not issue_registry.async_get_issue(
        DOMAIN, f"stop_missing_{entry.entry_id}_depot"
    )


async def test_removing_the_board_deletes_its_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test removing a board whose stops are gone deletes its issue."""
    serve_schedule(aioclient_mock, STATIC_URL, _without_depot())
    entry = url_feed(DEPOT_BOARD)
    await setup_feed(hass, entry)
    issue_id = f"stop_missing_{entry.entry_id}_depot"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    hass.config_entries.async_remove_subentry(entry, "depot")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
