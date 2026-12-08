"""Tests for adding GTFS feeds."""

import asyncio
import gc
from http import HTTPStatus
from itertools import pairwise
import threading
from typing import Any
from unittest.mock import patch
import warnings

from aiohttp import encode_basic_auth
from aiomobilitydatabase.feeds.static_index import StaticIndex
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    get_schema_suggested_value,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    EVENT_DATA_ENTRY_FLOW_PROGRESSED,
    FlowResultType,
)

from custom_components.mobility_data.client import cache_dir
from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gtfs.const import (
    CONF_API_KEY_URL,
    CONF_FEED_ID,
    CONF_NEEDS_API_KEY,
    CONF_SERVICE_ALERTS_URL,
    CONF_STATIC_FEED_ID,
    CONF_STATIC_URL,
    CONF_TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL,
)
from tests import CATALOG_URL, serve_catalog

from . import (
    ALERTS_URL,
    LATEST_URL,
    STATIC_URL,
    StreamedResponse,
    alerts_message,
    gtfs_zip,
    serve_schedule,
    start_discovery,
)

TRIP_UPDATES_URL = "https://transit.example.com/trip_updates.pb"


@pytest.mark.usefixtures("mock_catalog_feed", "mock_setup_entry")
async def test_discovery_builds_the_schedule(hass: HomeAssistant) -> None:
    """Test a picked feed is confirmed, then its schedule built, then added.

    The build shows each phase and how far it got; the schedule's index is
    left in the cache directory for setup.
    """
    result = await start_discovery(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": "Example Transit – Buses"}
    flow_id = result["flow_id"]

    fractions = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE)
    # Read the flow again when it says it changed, as the frontend does.
    phases: list[str] = []

    async def async_read_flow() -> None:
        result = await hass.config_entries.flow.async_configure(flow_id)
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            phases.append(result["progress_action"])

    @callback
    def async_flow_changed(event: Event[dict[str, Any]]) -> None:
        if event.data["flow_id"] == flow_id and event.data.get("refresh"):
            hass.async_create_task(async_read_flow())

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, async_flow_changed)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "build"
    assert result["progress_action"] == "download"
    await hass.async_block_till_done()

    assert "index" in phases
    assert fractions
    sent = [event.data["progress"] for event in fractions]
    assert all(0 <= fraction <= 1 for fraction in sent)
    # Rounded to a hundredth, and sent only when it moved.
    assert all(fraction == round(fraction, 2) for fraction in sent)
    assert all(a != b for a, b in pairwise(sent))
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.title == "Example Transit – Buses"
    assert entry.unique_id == "mdb-1"
    assert entry.data == {CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"}
    assert (cache_dir(hass) / "mdb-1").is_dir()


async def _confirm_and_build(hass: HomeAssistant) -> ConfigFlowResult:
    """Confirm the discovered feed and read the flow once its build ended."""
    result = await start_discovery(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_setup_reopens_the_built_schedule(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test setup opens the schedule the flow built, without downloading it again.

    The dataset's ETag is the same, so the schedule is downloaded once
    across the flow and the setup.
    """
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    handle = entry.runtime_data.static.data_or_none
    assert handle is not None
    assert [agency.name for agency in handle.agencies] == ["Flex Transit"]
    downloads = [
        url
        for method, url, *_ in aioclient_mock.mock_calls
        if method.upper() == "GET" and str(url) == LATEST_URL
    ]
    assert len(downloads) == 1
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        assert await hass.config_entries.async_unload(entry.entry_id)
        gc.collect()
    assert entry.state is ConfigEntryState.NOT_LOADED
    # An index dropped without being closed warns of its open database.
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


async def test_discovery_build_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a schedule that can't be downloaded aborts, saying why."""
    serve_catalog(aioclient_mock)
    aioclient_mock.head(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(LATEST_URL, status=HTTPStatus.NOT_FOUND)
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "build_failed"
    assert "404" in result["description_placeholders"]["error"]
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_discovery_build_disk_error(hass: HomeAssistant) -> None:
    """Test a schedule that can't be written aborts, saying why."""
    # A file where the cache directory goes: the index can't be written.
    cache = cache_dir(hass)
    await hass.async_add_executor_job(cache.parent.mkdir)
    await hass.async_add_executor_job(cache.write_bytes, b"")
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "build_failed"


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_flow_removed_after_the_build(hass: HomeAssistant) -> None:
    """Test a built schedule is closed when its flow goes without adding it."""
    result = await start_discovery(hass)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        hass.config_entries.flow.async_abort(flow_id)
        await hass.async_block_till_done()
        gc.collect()
    assert not hass.config_entries.async_entries(DOMAIN)
    # An index dropped without being closed warns of its open database.
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


async def test_flow_removed_during_the_build(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test removing the flow mid-download stops the build and adds nothing."""
    serve_catalog(aioclient_mock)
    downloading = asyncio.Event()
    stopped = asyncio.Event()

    async def respond(method: str, url: URL, _: Any) -> StreamedResponse:
        downloading.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        return StreamedResponse(method, url, gtfs_zip(), None)  # pragma: no cover

    aioclient_mock.head(LATEST_URL)
    aioclient_mock.get(LATEST_URL, side_effect=respond)
    result = await start_discovery(hass)
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {})
    await downloading.wait()
    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()
    assert stopped.is_set()
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.usefixtures("mock_catalog_feed")
async def test_flow_removed_while_indexing(hass: HomeAssistant) -> None:
    """Test removing the flow mid-index stops the build: no index, no progress."""
    indexing = threading.Event()
    resume = threading.Event()
    finished = threading.Event()
    raised: list[BaseException] = []
    build = StaticIndex.build

    def held_build(*args: Any, **kwargs: Any) -> StaticIndex:
        indexing.set()
        resume.wait(10)
        try:
            return build(*args, **kwargs)
        except BaseException as err:
            raised.append(err)
            raise
        finally:
            finished.set()

    result = await start_discovery(hass)
    flow_id = result["flow_id"]
    with patch.object(StaticIndex, "build", held_build):
        await hass.config_entries.flow.async_configure(flow_id, {})
        try:
            assert await hass.async_add_executor_job(indexing.wait, 10)
            hass.config_entries.flow.async_abort(flow_id)
            updates = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE)
        finally:
            resume.set()
        assert await hass.async_add_executor_job(finished.wait, 10)
        await hass.async_block_till_done()
    assert not updates
    # The cancel reached the build, which left no index behind.
    assert raised
    feed_dir = cache_dir(hass) / "mdb-1"
    assert not await hass.async_add_executor_job(lambda: list(feed_dir.glob("*.db")))


async def test_discovery_build_unexpected_error(hass: HomeAssistant) -> None:
    """Test an unexpected error building the schedule aborts."""

    async def fail(*_: Any) -> None:
        await asyncio.sleep(0)
        raise RuntimeError

    with patch("custom_components.mobility_data.config_flow.async_open_feed", fail):
        result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_discovery_already_configured(
    hass: HomeAssistant, catalog_entry: MockConfigEntry
) -> None:
    """Test a feed already added isn't offered again."""
    catalog_entry.add_to_hass(hass)
    result = await start_discovery(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_catalog_feed", "mock_setup_entry")
async def test_discovery_ignored_feed_is_offered(hass: HomeAssistant) -> None:
    """Test a feed the user ignored is offered when picked, and replaces the ignore."""
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="mdb-1").add_to_hass(
        hass
    )
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.source != SOURCE_IGNORE


@pytest.mark.usefixtures("mock_catalog_feed", "mock_setup_entry")
async def test_discovery_asks_for_the_api_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed whose realtime feeds take a key asks for it before the build.

    The form links the producer's page; surrounding whitespace is dropped,
    and the build checks the producer takes the key.
    """
    aioclient_mock.get(f"{ALERTS_URL}?key=secret", content=alerts_message("Detour"))
    result = await start_discovery(
        hass,
        **{
            CONF_NEEDS_API_KEY: True,
            CONF_API_KEY_URL: "https://transit.example.com/developers",
        },
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api_key"
    assert result["description_placeholders"] == {
        "name": "Example Transit – Buses",
        "url": "https://transit.example.com/developers",
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: " secret\n"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_FEED_TYPE: FeedType.GTFS,
        CONF_FEED_ID: "mdb-1",
        CONF_API_KEY: "secret",
    }


async def test_api_key_page_falls_back_to_the_catalog(hass: HomeAssistant) -> None:
    """Test the form links the feed's catalog page when the producer names none."""
    result = await start_discovery(hass, **{CONF_NEEDS_API_KEY: True})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["description_placeholders"]["url"] == (
        "https://mobilitydatabase.org/feeds/gtfs/mdb-1"
    )


@pytest.mark.usefixtures("mock_catalog_feed", "mock_setup_entry")
async def test_refused_api_key_is_asked_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a key the producer refuses is asked for again before the entry."""
    # The producer answers once the dialog shows the check.
    checking = asyncio.Event()

    async def respond(method: str, url: URL, _: Any) -> AiohttpClientMockResponse:
        async with asyncio.timeout(5):
            await checking.wait()
        if url.query["key"] == "wrong":
            return AiohttpClientMockResponse(
                method, url, status=HTTPStatus.UNAUTHORIZED
            )
        return AiohttpClientMockResponse(method, url, response=alerts_message("Detour"))

    aioclient_mock.get(ALERTS_URL, side_effect=respond)
    result = await start_discovery(hass, **{CONF_NEEDS_API_KEY: True})
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    # Read the flow again when it says it changed, as the frontend does.
    reads: list[ConfigFlowResult] = []

    async def async_read_flow() -> None:
        reads.append(result := await hass.config_entries.flow.async_configure(flow_id))
        if result.get("progress_action") == "check":
            checking.set()

    @callback
    def async_flow_changed(event: Event[dict[str, Any]]) -> None:
        if event.data["flow_id"] == flow_id and event.data.get("refresh"):
            hass.async_create_task(async_read_flow())

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, async_flow_changed)

    for api_key in ("wrong", "right"):
        checking.clear()
        result = await hass.config_entries.flow.async_configure(
            flow_id, {CONF_API_KEY: api_key}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["progress_action"] == "download"
        await hass.async_block_till_done()
        # The dialog said it checked the key with the producer, and a read
        # after the check got the flow's next result.
        *progress, result = reads
        assert progress[-1].get("progress_action") == "check"
        reads.clear()
        if api_key == "wrong":
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == "api_key"
            assert result["errors"] == {"base": "invalid_auth"}
            assert not hass.config_entries.async_entries(DOMAIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_API_KEY] == "right"


# The fixture feed with its stops left out: only its zone is served.
ZONE_ONLY = {
    "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n",
    "location_groups.txt": "location_group_id,location_group_name\n",
    "location_group_stops.txt": "location_group_id,stop_id\n",
    "trips.txt": "route_id,service_id,trip_id,trip_headsign\nZONE,WEEKDAYS,ZONE1,\n",
    "stop_times.txt": (
        "trip_id,arrival_time,departure_time,stop_id,location_id,"
        "location_group_id,start_pickup_drop_off_window,"
        "end_pickup_drop_off_window,stop_sequence,pickup_type,drop_off_type,"
        "pickup_booking_rule_id,drop_off_booking_rule_id\n"
        "ZONE1,,,,TOWN,,09:00:00,17:00:00,1,2,1,DAY_BEFORE,\n"
    ),
}


async def test_refused_api_key_without_stops_is_asked_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the key is checked for a feed without stops (zone-only Flex) too."""
    serve_catalog(aioclient_mock)
    serve_schedule(aioclient_mock, LATEST_URL, gtfs_zip(ZONE_ONLY))
    aioclient_mock.get(f"{ALERTS_URL}?key=wrong", status=HTTPStatus.UNAUTHORIZED)
    result = await start_discovery(hass, **{CONF_NEEDS_API_KEY: True})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "wrong"}
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api_key"
    assert result["errors"] == {"base": "invalid_auth"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("api_key", ["   ", "sécret", "sec\tret"])
async def test_invalid_api_key(hass: HomeAssistant, api_key: str) -> None:
    """Test a key that is empty or not printable ASCII is refused."""
    result = await start_discovery(hass, **{CONF_NEEDS_API_KEY: True})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: api_key}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "invalid_api_key"}


async def _start_gtfs_urls(hass: HomeAssistant) -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "gtfs_urls"}
    )


async def _build(hass: HomeAssistant, result: Any) -> Any:
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.usefixtures("mock_setup_entry")
async def test_gtfs_urls_adds_the_feed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed added by URL is built and titled by its agency.

    The entry keeps the URLs given, without surrounding whitespace, and the
    id of the schedule's index; a cleared field is left out.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    result = await _start_gtfs_urls(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gtfs_urls"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_STATIC_URL: f" {STATIC_URL}\n",
            CONF_TRIP_UPDATES_URL: "",
            CONF_SERVICE_ALERTS_URL: f"{ALERTS_URL} ",
        },
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Flex Transit"
    assert result["result"].unique_id == STATIC_URL
    static_feed_id = result["data"][CONF_STATIC_FEED_ID]
    assert result["data"] == {
        CONF_FEED_TYPE: FeedType.GTFS,
        CONF_STATIC_URL: STATIC_URL,
        CONF_SERVICE_ALERTS_URL: ALERTS_URL,
        CONF_STATIC_FEED_ID: static_feed_id,
    }
    assert (cache_dir(hass) / static_feed_id).is_dir()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_gtfs_urls_title_falls_back_to_the_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a feed whose agency has no name is titled by its schedule's host."""
    serve_schedule(
        aioclient_mock,
        STATIC_URL,
        gtfs_zip(
            {
                "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
                "A,,https://flex.example,America/Chicago\n"
            }
        ),
    )
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STATIC_URL: STATIC_URL}
    )
    result = await _build(hass, result)
    assert result["title"] == "transit.example.com"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_gtfs_urls_credentials_stay_out_of_the_id_and_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test credentials in the URLs are kept and sent, but not in the ID or title.

    The schedule's agency has no name, so the title is the URL's host.
    """
    serve_schedule(
        aioclient_mock,
        STATIC_URL,
        gtfs_zip(
            {
                "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
                "A,,https://flex.example,America/Chicago\n"
            }
        ),
    )
    aioclient_mock.get(ALERTS_URL, content=alerts_message("Detour"))
    static_url = "https://rider:secret@transit.example.com/gtfs.zip"
    alerts_url = "https://rider:s%40cret@transit.example.com/alerts.pb"
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_STATIC_URL: static_url, CONF_SERVICE_ALERTS_URL: alerts_url},
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "transit.example.com"
    assert result["result"].unique_id == STATIC_URL
    assert result["data"][CONF_STATIC_URL] == static_url
    assert result["data"][CONF_SERVICE_ALERTS_URL] == alerts_url
    # Each URL's own credentials, as Basic auth (percent-escapes decoded), to
    # the URL without them.
    assert {
        (method, str(url), headers["Authorization"])
        for method, url, _, headers in aioclient_mock.mock_calls
    } == {
        ("HEAD", STATIC_URL, encode_basic_auth("rider", "secret")),
        ("GET", STATIC_URL, encode_basic_auth("rider", "secret")),
        ("GET", ALERTS_URL, encode_basic_auth("rider", "s@cret")),
    }


@pytest.mark.parametrize(
    "configured",
    [STATIC_URL, "https://other:password@transit.example.com/gtfs.zip"],
    ids=["without_credentials", "other_credentials"],
)
async def test_gtfs_urls_already_configured_with_other_credentials(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, configured: str
) -> None:
    """Test a schedule URL differing only by its credentials is the same feed."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=STATIC_URL,
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_STATIC_URL: configured},
    ).add_to_hass(hass)
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_STATIC_URL: "https://rider:secret@transit.example.com/gtfs.zip"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        (
            {CONF_STATIC_URL: "ftp://transit.example.com/gtfs.zip"},
            "unsupported URL scheme",
        ),
        ({CONF_TRIP_UPDATES_URL: "http://[::1"}, "the URL doesn't parse"),
        (
            # Basic auth can't carry a colon in the user-id.
            {
                CONF_VEHICLE_POSITIONS_URL: (
                    "https://us%3Aer:pw@transit.example.com/vp.pb"
                )
            },
            "the URL's user-id holds a colon",
        ),
        ({CONF_SERVICE_ALERTS_URL: "alerts"}, "unsupported URL scheme"),
    ],
)
async def test_gtfs_urls_invalid(
    hass: HomeAssistant, bad: dict[str, str], problem: str
) -> None:
    """Test a URL no request can be made to is refused with the reason.

    What was entered is kept.
    """
    result = await _start_gtfs_urls(hass)
    user_input = {
        CONF_STATIC_URL: STATIC_URL,
        CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL,
        CONF_SERVICE_ALERTS_URL: ALERTS_URL,
        **bad,
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == dict.fromkeys(bad, "invalid_url")
    assert result["description_placeholders"] == {"problem": problem}
    schema = result["data_schema"].schema
    for key, value in user_input.items():
        assert get_schema_suggested_value(schema, key) == value


async def test_gtfs_urls_invalid_one_at_a_time(hass: HomeAssistant) -> None:
    """Test only the first URL that can't be fetched is named, with its reason.

    The reason is the form's, so naming more would name it for URLs it isn't
    about; the next is named once the first is corrected.
    """
    result = await _start_gtfs_urls(hass)
    user_input = {
        CONF_STATIC_URL: STATIC_URL,
        CONF_TRIP_UPDATES_URL: "http://[::1",
        CONF_VEHICLE_POSITIONS_URL: "ftp://transit.example.com/vp.pb",
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["errors"] == {CONF_TRIP_UPDATES_URL: "invalid_url"}
    assert result["description_placeholders"] == {"problem": "the URL doesn't parse"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**user_input, CONF_TRIP_UPDATES_URL: TRIP_UPDATES_URL}
    )
    assert result["errors"] == {CONF_VEHICLE_POSITIONS_URL: "invalid_url"}
    assert result["description_placeholders"] == {"problem": "unsupported URL scheme"}


async def test_gtfs_urls_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a schedule URL already added aborts before downloading anything."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=STATIC_URL,
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_STATIC_URL: STATIC_URL},
    ).add_to_hass(hass)
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STATIC_URL: f" {STATIC_URL}"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


async def test_gtfs_urls_build_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a schedule URL that can't be downloaded aborts, saying why."""
    aioclient_mock.head(STATIC_URL, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(STATIC_URL, status=HTTPStatus.NOT_FOUND)
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STATIC_URL: STATIC_URL}
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "build_failed"
    assert "404" in result["description_placeholders"]["error"]
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("refused", [LATEST_URL, CATALOG_URL])
async def test_discovery_refused_download_is_a_failed_build(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, refused: str
) -> None:
    """Test a refused schedule or export, which no key of the user's reaches, aborts.

    It isn't a refused key: the feed takes none.
    """
    if refused == LATEST_URL:
        serve_catalog(aioclient_mock)
    aioclient_mock.head(refused, status=HTTPStatus.FORBIDDEN)
    aioclient_mock.get(refused, status=HTTPStatus.FORBIDDEN)
    result = await _confirm_and_build(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "download_refused"
    assert result["description_placeholders"] == {
        "refused_url": refused,
        "status": "403",
    }
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_gtfs_urls_refused_download_is_a_failed_build(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a refused schedule URL without credentials aborts.

    A feed added by URL takes no key to ask for.
    """
    aioclient_mock.head(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    aioclient_mock.get(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STATIC_URL: STATIC_URL}
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "download_refused"
    assert result["description_placeholders"] == {
        "refused_url": STATIC_URL,
        "status": "401",
    }
    assert not hass.config_entries.async_entries(DOMAIN)


def _assert_refused_on(
    result: Any, user_input: dict[str, str], keys: list[str], refused: str
) -> None:
    """Assert the URLs form names the fields whose credentials were refused."""
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gtfs_urls"
    assert result["errors"] == dict.fromkeys(keys, "url_credentials_refused")
    assert result["description_placeholders"] == {
        "refused_url": refused,
        "status": "401",
    }
    schema = result["data_schema"].schema
    for key, value in user_input.items():
        assert get_schema_suggested_value(schema, key) == value


@pytest.mark.usefixtures("mock_setup_entry")
async def test_gtfs_urls_refused_schedule_credentials_are_asked_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test refused credentials in the schedule URL are shown on its field.

    What was entered is kept, and a corrected URL adds the feed.
    """
    aioclient_mock.head(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    aioclient_mock.get(STATIC_URL, status=HTTPStatus.UNAUTHORIZED)
    user_input = {CONF_STATIC_URL: STATIC_URL.replace("https://", "https://u:wrong@")}
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await _build(hass, result)
    _assert_refused_on(result, user_input, [CONF_STATIC_URL], STATIC_URL)
    assert not hass.config_entries.async_entries(DOMAIN)

    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL)
    corrected = STATIC_URL.replace("https://", "https://u:right@")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STATIC_URL: corrected}
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_STATIC_URL] == corrected


VEHICLE_POSITIONS_URL = "https://transit.example.com/vehicle_positions.pb"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_gtfs_urls_refused_realtime_credentials_are_asked_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test refused credentials in a realtime URL are shown on its field.

    The feed isn't added: every realtime query would raise the refusal of
    credentials the user gave. What was entered is kept, and a corrected URL
    adds the feed.
    """
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(VEHICLE_POSITIONS_URL, status=HTTPStatus.UNAUTHORIZED)
    aioclient_mock.get(ALERTS_URL, content=alerts_message("Detour"))
    user_input = {
        CONF_STATIC_URL: STATIC_URL,
        CONF_VEHICLE_POSITIONS_URL: VEHICLE_POSITIONS_URL.replace(
            "https://", "https://rider:wrong@"
        ),
        CONF_SERVICE_ALERTS_URL: ALERTS_URL,
    }
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await _build(hass, result)
    _assert_refused_on(
        result, user_input, [CONF_VEHICLE_POSITIONS_URL], VEHICLE_POSITIONS_URL
    )
    assert not hass.config_entries.async_entries(DOMAIN)

    aioclient_mock.clear_requests()
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(VEHICLE_POSITIONS_URL, content=alerts_message())
    aioclient_mock.get(ALERTS_URL, content=alerts_message("Detour"))
    corrected = VEHICLE_POSITIONS_URL.replace("https://", "https://rider:right@")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**user_input, CONF_VEHICLE_POSITIONS_URL: corrected}
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_VEHICLE_POSITIONS_URL] == corrected


async def test_gtfs_urls_refused_credentials_name_each_field_with_the_url(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a refused URL given for several kinds of update is named on each."""
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(VEHICLE_POSITIONS_URL, status=HTTPStatus.UNAUTHORIZED)
    refused = VEHICLE_POSITIONS_URL.replace("https://", "https://rider:wrong@")
    user_input = {
        CONF_STATIC_URL: STATIC_URL,
        CONF_TRIP_UPDATES_URL: refused,
        CONF_VEHICLE_POSITIONS_URL: refused,
    }
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await _build(hass, result)
    _assert_refused_on(
        result,
        user_input,
        [CONF_TRIP_UPDATES_URL, CONF_VEHICLE_POSITIONS_URL],
        VEHICLE_POSITIONS_URL,
    )


async def test_gtfs_urls_refused_realtime_without_credentials_is_added(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a realtime URL without credentials refused doesn't stop the feed.

    Like any other failure of a realtime feed, it is skipped until it works;
    a warning names the field and the URL, without its query, which can
    hold a key.
    """
    refused = f"{VEHICLE_POSITIONS_URL}?key=secret"
    serve_schedule(aioclient_mock, STATIC_URL)
    aioclient_mock.get(refused, status=HTTPStatus.UNAUTHORIZED)
    result = await _start_gtfs_urls(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_STATIC_URL: STATIC_URL, CONF_VEHICLE_POSITIONS_URL: refused},
    )
    result = await _build(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert any(call[1] == URL(refused) for call in aioclient_mock.mock_calls)
    assert (
        f"The vehicle positions URL {VEHICLE_POSITIONS_URL} refused the request "
        "(401); it is skipped until it accepts it"
    ) in caplog.text
    assert "secret" not in caplog.text
