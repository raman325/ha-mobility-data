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

from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_USER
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
    CONF_FEED,
    CONF_FEED_TYPE,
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


# How the picker labels each kind of feed.
GBFS_LABEL = "Bike & scooter share: "
GTFS_LABEL = "Transit: "


def _options(result: Any) -> list[tuple[str, str]]:
    selector = next(
        value for key, value in result["data_schema"].schema.items() if key == CONF_FEED
    )
    return [(option["value"], option["label"]) for option in selector.config["options"]]


def _kind_options(result: Any, kind_label: str) -> list[tuple[str, str]]:
    """Return the options of one kind, without the label saying the kind."""
    return [
        (value, label.removeprefix(kind_label))
        for value, label in _options(result)
        if label.startswith(kind_label)
    ]


def _gbfs_options(result: Any) -> list[tuple[str, str]]:
    return _kind_options(result, GBFS_LABEL)


def _gtfs_options(result: Any) -> list[tuple[str, str]]:
    return _kind_options(result, GTFS_LABEL)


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


BROKEN_URL = "https://gbfs.example.com/broken/gbfs.json"


async def _pick(
    hass: HomeAssistant, feed_id: str, location: dict[str, float] = HOME
) -> Any:
    result = await _search(hass, location)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FEED: feed_id}
    )


def _shown_pick(result: Any) -> Any:
    return get_schema_suggested_value(result["data_schema"].schema, CONF_FEED)


@pytest.mark.usefixtures("mock_catalog", "mock_setup_entry")
async def test_feeds_pick_adds_system(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a picked system is read, then added, in the same flow."""
    mock_feed(aioclient_mock, "v3")
    result = await _pick(hass, "gbfs-example")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example Bikes"
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL}
    assert result["result"].unique_id == "example_bikes"
    assert result["result"].source == SOURCE_USER
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_catalog", "mock_setup_entry")
async def test_feeds_pick_that_cannot_be_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick that can't be read says why, keeping the list to pick again."""
    mock_feed(aioclient_mock, "v3")
    aioclient_mock.get(BROKEN_URL, exc=ClientError())
    result = await _pick(hass, "gbfs-broken")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "feeds"
    assert result["errors"] == {"base": "cannot_connect"}
    assert _shown_pick(result) == "gbfs-broken"
    assert _gbfs_options(result) == ALL_NEAR_HOME

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FEED: "gbfs-example"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example Bikes"


async def test_feeds_pick_says_why_a_url_cannot_be_fetched(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick whose URL no request can be made to says why."""
    header = load_fixture("feeds_v2.csv", DOMAIN).splitlines()[0]
    aioclient_mock.get(
        CATALOG_URL,
        text=(
            f"{header}\n"
            "gbfs-bad,gbfs,,US,New York,New York,Bad Bikes,,,,,,"
            "http://[::1/gbfs.json,0,,,,,"
            "40.6,40.8,-74.1,-73.9,2026-11-29 02:49:12+00:00,active,,,\n"
        ),
    )
    result = await _pick(hass, "gbfs-bad")
    assert result["errors"] == {"base": "invalid_url"}
    assert result["description_placeholders"] == {"problem": "the URL doesn't parse"}


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_pick_that_needs_credentials(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a picked system that refuses access says to add it by its URL."""
    aioclient_mock.get(V3_URL, status=HTTPStatus.UNAUTHORIZED)
    result = await _pick(hass, "gbfs-example")
    assert result["errors"] == {"base": "catalog_authentication_required"}


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_pick_unexpected_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected error reading a pick is reported and logged."""
    mock_feed(aioclient_mock, "v3")
    with patch(
        "aiomobilitydatabase.feeds.GbfsFeedHandle.get_system_info",
        side_effect=RuntimeError,
    ):
        result = await _pick(hass, "gbfs-example")
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected exception reading a GBFS system" in caplog.text


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_pick_system_already_added(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a pick whose system is added under another URL isn't added again."""
    mock_feed(aioclient_mock, "v3")
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: MIRROR_URL},
    ).add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_catalog", "mock_setup_entry")
async def test_feeds_ignored_pick_is_added(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test picking a system the user ignored adds it, ending the ignore."""
    mock_feed(aioclient_mock, "v3")
    ignored = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_bikes"
    )
    ignored.add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert hass.config_entries.async_get_entry(ignored.entry_id) is None
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.unique_id == "example_bikes"


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_ignored_pick_that_fails_stays_ignored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a picked system the user ignored stays ignored if it can't be read."""
    aioclient_mock.get(V3_URL, exc=ClientError())
    ignored = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id="example_bikes"
    )
    ignored.add_to_hass(hass)
    result = await _pick(hass, "gbfs-example")
    assert result["errors"] == {"base": "cannot_connect"}
    assert hass.config_entries.async_get_entry(ignored.entry_id) is not None


@pytest.mark.usefixtures("mock_setup_entry")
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
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example Bikes Mirror"


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_labels_fall_back_to_english(hass: HomeAssistant) -> None:
    """Test a label missing from the system language is given in English."""
    hass.config.language = "de"
    result = await _search(hass)
    assert _gbfs_options(result) == ALL_NEAR_HOME
    assert _gtfs_options(result) == ALL_GTFS_NEAR_HOME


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
            {"stop", "trip", "on_demand", "nearby"},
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
    assert _gtfs_options(result) == ALL_GTFS_NEAR_HOME


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_each_kind_by_its_label(hass: HomeAssistant) -> None:
    """Test one list holds both kinds, bike and scooter share first."""
    result = await _search(hass)
    assert _options(result) == [
        *((value, GBFS_LABEL + label) for value, label in ALL_NEAR_HOME),
        *((value, GTFS_LABEL + label) for value, label in ALL_GTFS_NEAR_HOME),
    ]


@pytest.mark.usefixtures("mock_catalog")
async def test_search_lists_only_the_kinds_found(hass: HomeAssistant) -> None:
    """Test a search finding only transit feeds lists only those."""
    result = await _search(hass, SOUTH_JERSEY)
    _assert_feeds(result)
    assert _options(result) == [
        ("mdb-3", f"{GTFS_LABEL}Example Transit – Statewide Rail (large region)")
    ]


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
    assert _gtfs_options(result) == ALL_GTFS_NEAR_HOME[1:]


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_gtfs_pick_asks_for_the_api_key(hass: HomeAssistant) -> None:
    """Test picking a feed whose realtime feed takes a key asks for it.

    The form links the producer's page; nothing is downloaded before.
    """
    result = await _pick(hass, "mdb-1")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api_key"
    assert result["description_placeholders"] == {
        "name": "Example Transit – Buses",
        "url": "https://transit.example.com/developers",
    }


@pytest.mark.usefixtures("mock_catalog")
async def test_feeds_gtfs_pick_already_in_progress(hass: HomeAssistant) -> None:
    """Test a transit feed another flow is adding isn't added twice."""
    result = await _pick(hass, "mdb-1")
    assert result["step_id"] == "api_key"
    result = await _pick(hass, "mdb-1")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"
