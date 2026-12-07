"""Tests for finding feeds in the catalog."""

from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    get_schema_suggested_value,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobility_data.config_flow import MobilityDataConfigFlow
from custom_components.mobility_data.const import (
    CONF_FEED_TYPE,
    CONF_GBFS_FEEDS,
    CONF_GTFS_FEEDS,
    DOMAIN,
    FeedType,
)
from custom_components.mobility_data.gtfs.const import CONF_FEED_ID

from . import CATALOG_URL, serve_catalog
from .gbfs import MIRROR_URL, MIXED_URL, V3_URL, mock_feed, serve_edited_feed

HOME = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 5000}
# Nowhere near a system: the south of New Zealand.
NOWHERE = {CONF_LATITUDE: -45.0, CONF_LONGITUDE: 170.0}
ALL_NEAR_HOME = [
    ("gbfs-broken", "Broken Bikes"),
    ("gbfs-example", "Example Bikes"),
    ("gbfs-mirror", "Example Bikes Mirror"),
    ("gbfs-scooters", "Example Scooters (gbfs-scooters)"),
    ("gbfs-scooters-mixed", "Example Scooters (gbfs-scooters-mixed)"),
    ("gbfs-unnamed", "gbfs-unnamed"),
]


async def _start_search(hass: HomeAssistant) -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "search"}
    )


async def _search(hass: HomeAssistant, location: dict[str, float] = HOME) -> Any:
    result = await _start_search(hass)
    return await _search_again(hass, result, location)


async def _search_again(
    hass: HomeAssistant, result: Any, location: dict[str, float] = HOME
) -> Any:
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCATION: location}
    )


def _shown_location(result: Any) -> Any:
    return get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION)


def _options(result: Any, field: str) -> list[tuple[str, str]]:
    selector = next(
        value for key, value in result["data_schema"].schema.items() if key == field
    )
    return [(option["value"], option["label"]) for option in selector.config["options"]]


def _gbfs_options(result: Any) -> list[tuple[str, str]]:
    return _options(result, CONF_GBFS_FEEDS)


def _assert_feeds(result: Any) -> None:
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "feeds"
    assert result["errors"] == {}


async def test_menu(hass: HomeAssistant) -> None:
    """Test the user step asks how to find the feed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["search", "gbfs_url", "gtfs_urls"]


async def test_search_starts_at_home(hass: HomeAssistant) -> None:
    """Test the search circle starts at home with a 5 km radius."""
    result = await _start_search(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "search"
    assert _shown_location(result) == HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_gbfs_systems(hass: HomeAssistant) -> None:
    """Test systems near home are listed, without unusable or replaced ones.

    A provider running several systems gets each labeled with its feed id.
    """
    result = await _search(hass)
    _assert_feeds(result)
    assert _gbfs_options(result) == ALL_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_systems_inside_the_circle(hass: HomeAssistant) -> None:
    """Test a circle around a system's whole coverage still lists it."""
    result = await _search(hass, {**HOME, CONF_RADIUS: 50000})
    _assert_feeds(result)
    assert _gbfs_options(result) == ALL_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_nearest_first(hass: HomeAssistant) -> None:
    """Test systems are listed nearest first, those covering the center by id.

    The center is inside the coverage of most systems, 2.5 km east of the
    scooters'.
    """
    result = await _search(hass, {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -73.92})
    _assert_feeds(result)
    assert _gbfs_options(result) == [
        ("gbfs-broken", "Broken Bikes"),
        ("gbfs-example", "Example Bikes"),
        ("gbfs-mirror", "Example Bikes Mirror"),
        ("gbfs-unnamed", "gbfs-unnamed"),
        ("gbfs-scooters", "Example Scooters (gbfs-scooters)"),
        ("gbfs-scooters-mixed", "Example Scooters (gbfs-scooters-mixed)"),
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_default_radius(hass: HomeAssistant) -> None:
    """Test a circle without a radius gets the default 5 km one.

    The center is 3.3 km north of the coverage of most systems: 2 km doesn't
    reach them, 5 km does, and the scooters further south stay out.
    """
    north = {CONF_LATITUDE: 40.83, CONF_LONGITUDE: -74.0}
    result = await _search(hass, {**north, CONF_RADIUS: 2000})
    assert result["errors"] == {"base": "no_feeds"}

    result = await _search_again(hass, result, north)
    _assert_feeds(result)
    assert _gbfs_options(result) == [
        ("gbfs-broken", "Broken Bikes"),
        ("gbfs-example", "Example Bikes"),
        ("gbfs-mirror", "Example Bikes Mirror"),
        ("gbfs-unnamed", "gbfs-unnamed"),
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_leaves_out_configured_systems(hass: HomeAssistant) -> None:
    """Test systems already added are left out; an ignored one is not.

    A label repeated only by a system left out stays bare.
    """
    for unique_id, url in (("example_bikes", V3_URL), ("mixed_scooters", MIXED_URL)):
        MockConfigEntry(
            domain=DOMAIN,
            unique_id=unique_id,
            data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
        ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_scooters"
    ).add_to_hass(hass)
    result = await _search(hass)
    assert _gbfs_options(result) == [
        ("gbfs-broken", "Broken Bikes"),
        ("gbfs-mirror", "Example Bikes Mirror"),
        ("gbfs-scooters", "Example Scooters"),
        ("gbfs-unnamed", "gbfs-unnamed"),
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_leaves_out_systems_configured_with_credentials(
    hass: HomeAssistant,
) -> None:
    """Test a system added by its URL with credentials isn't offered again."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={
            CONF_FEED_TYPE: FeedType.GBFS,
            CONF_URL: V3_URL.replace("https://", "https://user:secret@"),
        },
    ).add_to_hass(hass)
    result = await _search(hass)
    assert ("gbfs-example", "Example Bikes") not in _gbfs_options(result)


async def test_search_again_revalidates_the_kept_export(
    hass: HomeAssistant, mock_catalog: AiohttpClientMocker
) -> None:
    """Test a second search in the flow asks whether the kept export changed.

    Each search releases the parsed export; the copy kept in the cache
    directory is revalidated instead of downloaded again.
    """
    result = await _search(hass, NOWHERE)
    assert result["errors"] == {"base": "no_feeds"}
    _assert_feeds(await _search_again(hass, result))
    assert [headers for *_, headers in mock_catalog.mock_calls] == [
        None,
        {"If-None-Match": '"v1"'},
    ]


async def test_search_new_flow_revalidates_the_kept_export(
    hass: HomeAssistant, mock_catalog: AiohttpClientMocker
) -> None:
    """Test a new flow's search revalidates the export the last one kept."""
    _assert_feeds(await _search(hass))
    _assert_feeds(await _search(hass))
    assert [headers for *_, headers in mock_catalog.mock_calls] == [
        None,
        {"If-None-Match": '"v1"'},
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_finds_nothing(hass: HomeAssistant) -> None:
    """Test a circle without usable systems asks for another one.

    The circle searched is shown again, with the default radius filled in.
    """
    result = await _search(hass, NOWHERE)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "search"
    assert result["errors"] == {"base": "no_feeds"}
    assert _shown_location(result) == {**NOWHERE, CONF_RADIUS: 5000}

    _assert_feeds(await _search_again(hass, result))


@pytest.mark.parametrize(
    ("serve", "error"),
    [
        pytest.param({"exc": ClientError()}, "cannot_connect", id="unreachable"),
        pytest.param({"text": "not an export"}, "catalog_unreadable", id="unreadable"),
        pytest.param({"status": HTTPStatus.FORBIDDEN}, "cannot_connect", id="refused"),
    ],
)
async def test_search_catalog_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    serve: dict[str, Any],
    error: str,
) -> None:
    """Test a catalog that can't be read is reported and searched again."""
    aioclient_mock.get(CATALOG_URL, **serve)
    result = await _search(hass)
    assert result["step_id"] == "search"
    assert result["errors"] == {"base": error}
    assert _shown_location(result) == HOME

    aioclient_mock.clear_requests()
    serve_catalog(aioclient_mock)
    _assert_feeds(await _search_again(hass, result))


@pytest.mark.usefixtures("mock_catalog")
async def test_search_unexpected_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an unexpected error is reported and logged, and the flow recovers."""
    # The library turns any failure of the export into its own errors, so
    # the unexpected one comes from the search itself.
    with patch(
        "custom_components.mobility_data.config_flow.async_find_gbfs_feeds",
        side_effect=RuntimeError,
    ):
        result = await _search(hass)
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected exception searching the catalog" in caplog.text

    _assert_feeds(await _search_again(hass, result))


async def test_search_invalid_radius(
    hass: HomeAssistant, mock_catalog: AiohttpClientMocker
) -> None:
    """Test a radius of 0 is refused before the catalog is read."""
    location = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 0}
    result = await _search(hass, location)
    assert result["errors"] == {CONF_LOCATION: "invalid_radius"}
    assert _shown_location(result) == location
    assert mock_catalog.call_count == 0

    _assert_feeds(await _search_again(hass, result))


@pytest.mark.usefixtures("mock_catalog")
@pytest.mark.parametrize("user_input", [{}, {CONF_GBFS_FEEDS: []}])
async def test_feeds_nothing_selected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, user_input: dict[str, Any]
) -> None:
    """Test submitting no picks asks for one."""
    mock_feed(aioclient_mock, "v3")
    result = await _search(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "feeds"
    assert result["errors"] == {"base": "nothing_selected"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GBFS_FEEDS: ["gbfs-example"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered"


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_start_discovery_flows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test each pick is offered under Discovered."""
    mock_feed(aioclient_mock, "v3")
    mock_feed(aioclient_mock, "v3_dockless")
    result = await _search(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GBFS_FEEDS: ["gbfs-example", "gbfs-scooters"]}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered"
    assert result["description_placeholders"] == {"count": "2"}
    assert sorted(
        (
            flow["context"]["source"],
            flow["step_id"],
            flow["context"]["title_placeholders"]["name"],
        )
        for flow in hass.config_entries.flow.async_progress()
    ) == [
        (SOURCE_INTEGRATION_DISCOVERY, "discovery_confirm", "Example Bikes"),
        (SOURCE_INTEGRATION_DISCOVERY, "discovery_confirm", "Example Scooters"),
    ]


BROKEN_URL = "https://gbfs.example.com/broken/gbfs.json"
MARKDOWN_URL = "https://gbfs.example.com/tokyo/gbfs.json"
TOKYO = {CONF_LATITUDE: 35.7, CONF_LONGITUDE: 139.7}
ALREADY_IN_PROGRESS = "It's already waiting under **Discovered**, or being added."


async def _pick(
    hass: HomeAssistant, *feed_ids: str, location: dict[str, float] = HOME
) -> Any:
    result = await _search(hass, location)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GBFS_FEEDS: list(feed_ids)}
    )


def _discovery_flows(hass: HomeAssistant) -> list[str]:
    return sorted(
        flow["context"]["title_placeholders"]["name"]
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_INTEGRATION_DISCOVERY
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_skip_picks_that_cannot_be_added(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick that fails the check is named and not offered."""
    mock_feed(aioclient_mock, "v3")
    aioclient_mock.get(BROKEN_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-example", "gbfs-broken")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered_with_skips"
    assert result["description_placeholders"] == {
        "count": "1",
        "skipped": "- Broken Bikes: Failed to connect",
    }
    assert _discovery_flows(hass) == ["Example Bikes"]


async def test_feeds_skip_says_why_a_url_cannot_be_fetched(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick whose URL no request can be made to is named with the reason."""
    header = load_fixture("feeds_v2.csv", DOMAIN).splitlines()[0]
    aioclient_mock.get(
        CATALOG_URL,
        text=(
            f"{header}\n"
            "gbfs-bad,gbfs,,US,New York,New York,Bad Bikes,,,,,,"
            "https://us%3Aer:pw@gbfs.example.com/gbfs.json,0,,,,,"
            "40.6,40.8,-74.1,-73.9,2026-11-29 02:49:12+00:00,active,,,\n"
        ),
    )
    result = await _pick(hass, "gbfs-bad")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"] == {
        "skipped": "- Bad Bikes: The URL can't be fetched: "
        "the URL's user-id holds a colon."
    }


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_nothing_added(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test picks that all fail end the flow without offering anything."""
    aioclient_mock.get(BROKEN_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-broken")
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"] == {
        "skipped": "- Broken Bikes: Failed to connect"
    }
    assert _discovery_flows(hass) == []


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_reasons_fall_back_to_english(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a reason missing from the system language is given in English."""
    hass.config.language = "de"
    aioclient_mock.get(BROKEN_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-broken")
    assert result["description_placeholders"]["skipped"] == (
        "- Broken Bikes: Failed to connect"
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_names_are_escaped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a name is kept from reading as Markdown in the message."""
    aioclient_mock.get(MARKDOWN_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-markdown", location=TOKYO)
    assert result["description_placeholders"]["skipped"] == (
        r"- Bike\_Share \*Tokyo\*: Failed to connect"
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_skip_system_already_added(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick whose system is added under another URL is skipped."""
    mock_feed(aioclient_mock, "v3")
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: MIRROR_URL},
    ).add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"]["skipped"] == (
        "- Example Bikes: This feed is already added."
    )
    assert _discovery_flows(hass) == []


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_pick_reloads_retrying_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test picking a system whose entry is retrying setup reloads that entry."""
    mock_feed(aioclient_mock, "v3")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: MIRROR_URL},
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"]["skipped"] == (
        "- Example Bikes: This feed is already added."
    )
    reload.assert_called_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_skip_system_already_offered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick whose discovery is already pending is named, not counted."""
    mock_feed(aioclient_mock, "v3")
    mock_feed(aioclient_mock, "v3_dockless")
    result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "discovered"

    result = await _pick(hass, "gbfs-example", "gbfs-scooters")
    assert result["reason"] == "discovered_with_skips"
    assert result["description_placeholders"] == {
        "count": "1",
        "skipped": f"- Example Bikes: {ALREADY_IN_PROGRESS}",
    }
    assert _discovery_flows(hass) == ["Example Bikes", "Example Scooters"]


@pytest.mark.usefixtures("mock_catalog", "mock_setup_entry")
async def test_feeds_ignored_pick_is_offered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a picked system the user ignored is offered; adding it ends the ignore."""
    mock_feed(aioclient_mock, "v3")
    ignored = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_bikes"
    )
    ignored.add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "discovered"
    assert result["description_placeholders"] == {"count": "1"}
    assert hass.config_entries.async_get_entry(ignored.entry_id) is not None
    [discovery] = hass.config_entries.flow.async_progress()
    assert discovery["context"]["title_placeholders"] == {"name": "Example Bikes"}

    result = await hass.config_entries.flow.async_configure(discovery["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert hass.config_entries.async_get_entry(ignored.entry_id) is None
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.unique_id == "example_bikes"


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_ignored_pick_that_fails_stays_ignored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a picked system the user ignored stays ignored if it can't be added."""
    aioclient_mock.get(V3_URL, exc=ClientError())
    ignored = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_bikes"
    )
    ignored.add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "nothing_added"
    assert hass.config_entries.async_get_entry(ignored.entry_id) is not None
    assert _discovery_flows(hass) == []


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_same_system_twice(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test two catalog entries of one system offer it once, naming the second."""
    mock_feed(aioclient_mock, "v3")
    aioclient_mock.get(MIRROR_URL, text=load_fixture("gbfs/v3/gbfs.json", DOMAIN))
    result = await _pick(hass, "gbfs-example", "gbfs-mirror")
    assert result["reason"] == "discovered_with_skips"
    assert result["description_placeholders"] == {
        "count": "1",
        "skipped": "- Example Bikes Mirror: Same system as Example Bikes",
    }
    assert _discovery_flows(hass) == ["Example Bikes"]


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_same_system_twice_first_fails(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a system is offered from its second catalog entry if the first fails."""
    mock_feed(aioclient_mock, "v3")
    aioclient_mock.get(MIRROR_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-mirror", "gbfs-example")
    assert result["reason"] == "discovered_with_skips"
    assert result["description_placeholders"] == {
        "count": "1",
        "skipped": "- Example Bikes Mirror: Failed to connect",
    }
    assert _discovery_flows(hass) == ["Example Bikes"]


async def test_feeds_title_falls_back_to_the_catalog_name(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a system without a name or operator is titled as the catalog names it."""

    def without_names(document: dict[str, Any]) -> None:
        del document["data"]["name"]
        del document["data"]["operator"]

    await serve_edited_feed(hass, aioclient_mock, {"system_information": without_names})
    aioclient_mock.get(MIRROR_URL, text=load_fixture("gbfs/v3/gbfs.json", DOMAIN))
    serve_catalog(aioclient_mock)
    result = await _pick(hass, "gbfs-mirror")
    assert result["reason"] == "discovered"
    assert _discovery_flows(hass) == ["Example Bikes Mirror"]


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_check_unexpected_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected error checking a pick skips it and is logged."""
    mock_feed(aioclient_mock, "v3")
    with patch(
        "aiomobilitydatabase.feeds.GbfsFeedHandle.get_system_info",
        side_effect=RuntimeError,
    ):
        result = await _pick(hass, "gbfs-example")
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"]["skipped"] == (
        "- Example Bikes: Unexpected error"
    )
    assert "Unexpected exception reading a GBFS system" in caplog.text
    assert _discovery_flows(hass) == []


@pytest.mark.parametrize(
    ("entry", "subentry_types"),
    [
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN, data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL}
            ),
            {"station", "area"},
            id="gbfs",
        ),
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN, data={CONF_FEED_TYPE: FeedType.GTFS, "feed_id": "mdb-1"}
            ),
            set(),
            id="gtfs",
        ),
        pytest.param(
            MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="mdb-1"),
            set(),
            id="ignored",
        ),
    ],
)
async def test_subentry_types_by_feed_type(
    hass: HomeAssistant, entry: MockConfigEntry, subentry_types: set[str]
) -> None:
    """Test an entry offers the subentries of its feed type; an ignored one none."""
    entry.add_to_hass(hass)
    assert (
        set(MobilityDataConfigFlow.async_get_supported_subentry_types(entry))
        == subentry_types
    )


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                title="Example Transit – Buses",
                unique_id="mdb-1",
                data={CONF_FEED_TYPE: FeedType.GTFS, "feed_id": "mdb-1"},
            ),
            id="gtfs",
        ),
        pytest.param(
            MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="mdb-1"),
            id="ignored",
        ),
    ],
)
async def test_reconfigure_non_gbfs_entry_aborts(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test only a GBFS entry can be reconfigured."""
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_not_supported"


ALL_GTFS_NEAR_HOME = [
    ("mdb-1", "Example Transit – Buses"),
    ("mdb-3", "Example Transit – Statewide Rail (large region)"),
]
# Inside mdb-3's region only.
SOUTH_JERSEY = {CONF_LATITUDE: 39.5, CONF_LONGITUDE: -75.0, CONF_RADIUS: 5000}


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_gtfs_feeds(hass: HomeAssistant) -> None:
    """Test transit feeds near home are listed, noting those of a large region."""
    result = await _search(hass)
    _assert_feeds(result)
    assert _options(result, CONF_GTFS_FEEDS) == ALL_GTFS_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_shows_only_fields_with_feeds(hass: HomeAssistant) -> None:
    """Test a kind of feed the search found none of has no field."""
    result = await _search(hass, SOUTH_JERSEY)
    _assert_feeds(result)
    assert list(result["data_schema"].schema) == [CONF_GTFS_FEEDS]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_leaves_out_configured_gtfs_feeds(hass: HomeAssistant) -> None:
    """Test a transit feed already added isn't listed; an ignored one is."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="mdb-1",
        data={CONF_FEED_TYPE: FeedType.GTFS, CONF_FEED_ID: "mdb-1"},
    ).add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="mdb-3").add_to_hass(
        hass
    )
    result = await _search(hass)
    assert _options(result, CONF_GTFS_FEEDS) == ALL_GTFS_NEAR_HOME[1:]


async def _pick_gtfs(hass: HomeAssistant, *feed_ids: str) -> Any:
    result = await _search(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GTFS_FEEDS: list(feed_ids)}
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_gtfs_picks_start_discovery_flows(hass: HomeAssistant) -> None:
    """Test each transit pick is offered under Discovered without a download.

    Confirming one whose realtime feed takes a key asks for it, linking
    the producer's page.
    """
    result = await _pick_gtfs(hass, "mdb-1", "mdb-3")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered"
    assert result["description_placeholders"] == {"count": "2"}
    assert _discovery_flows(hass) == [
        "Example Transit – Buses",
        "Example Transit – Statewide Rail",
    ]
    [flow] = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["unique_id"] == "mdb-1"
    ]
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["step_id"] == "api_key"
    assert result["description_placeholders"]["url"] == (
        "https://transit.example.com/developers"
    )


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_gbfs_and_gtfs_picks(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test bike share and transit picks are offered together."""
    mock_feed(aioclient_mock, "v3")
    result = await _search(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GBFS_FEEDS: ["gbfs-example"], CONF_GTFS_FEEDS: ["mdb-3"]},
    )
    assert result["reason"] == "discovered"
    assert result["description_placeholders"] == {"count": "2"}
    assert _discovery_flows(hass) == [
        "Example Bikes",
        "Example Transit – Statewide Rail",
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_skip_gtfs_feed_already_offered(hass: HomeAssistant) -> None:
    """Test a transit feed already waiting under Discovered is named as skipped."""
    await _pick_gtfs(hass, "mdb-3")
    result = await _pick_gtfs(hass, "mdb-3")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "nothing_added"
    assert result["description_placeholders"] == {
        "skipped": "- Example Transit – Statewide Rail (large region): "
        + ALREADY_IN_PROGRESS
    }
