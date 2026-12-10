"""Tests for the GBFS config flow."""

from collections.abc import Callable
from datetime import timedelta
from http import HTTPStatus
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError, encode_basic_auth
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_object_fixture,
    get_schema_suggested_value,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import (
    DOMAIN as ZONE_DOMAIN,
    ZoneEntityStateAttribute,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryDataWithId,
)
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    CONF_URL,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from custom_components.mobility_data.const import CONF_FEED_TYPE, DOMAIN, FeedType
from custom_components.mobility_data.gbfs.const import (
    CONF_SHOW_ON_MAP,
    CONF_STATION_ID,
    SUBENTRY_TYPE_AREA,
    SUBENTRY_TYPE_STATION,
)

from . import (
    BASE_URL,
    DOCKLESS_URL,
    HOME_AREA,
    MIRROR_URL,
    V2_DOCKLESS_URL,
    V2_URL,
    V3_URL,
    mock_feed,
    serve_edited_feed,
    start_gbfs_url_flow,
)

STATION_INFORMATION_TTL = timedelta(seconds=300)


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test adding a system by its discovery URL."""
    result = await start_gbfs_url_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gbfs_url"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example Bikes"
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL}
    assert result["result"].unique_id == "example_bikes"


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_user_flow_strips_whitespace(hass: HomeAssistant) -> None:
    """Test a discovery URL is read and kept without surrounding whitespace."""
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f" {V3_URL}\n"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_sends_the_credentials_to_every_file(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a URL's credentials go, as Basic auth, to each file it is read by.

    Percent-escapes are decoded, and the pair encoded in Latin-1 as the
    library encodes a URL's. The entry keeps the URL as entered.
    """
    mock_feed(aioclient_mock, "v3")
    url = V3_URL.replace("https://", "https://rider:s%40p%C3%A9ss@")
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url}
    assert {
        (sent.path, headers["Authorization"])
        for _, sent, _, headers in aioclient_mock.mock_calls
    } == {
        (f"/v3/{name}.json", encode_basic_auth("rider", "s@péss", "latin-1"))
        for name in ("gbfs", "system_information", "station_information")
    } | {("/v3/station_status.json", encode_basic_auth("rider", "s@péss", "latin-1"))}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_files_own_credentials_win(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a listed file URL with credentials of its own is sent those.

    The URL's credentials go to every other file at its origin.
    """

    def own_credentials(document: dict[str, Any]) -> None:
        for feed in document["data"]["feeds"]:
            if feed["name"] == "station_status":
                feed["url"] = feed["url"].replace("https://", "https://feed:own@")

    await serve_edited_feed(hass, aioclient_mock, {"gbfs": own_credentials})
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: V3_URL.replace("https://", "https://rider:secret@")},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    sent = {url.path: headers for _, url, _, headers in aioclient_mock.mock_calls}
    assert sent["/v3/station_status.json"]["Authorization"] == encode_basic_auth(
        "feed", "own"
    )
    assert sent["/v3/station_information.json"]["Authorization"] == (
        encode_basic_auth("rider", "secret")
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_files_own_credentials_refused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a listed file at the URL's origin refusing its own credentials.

    The URL's credentials weren't sent there: the system gives the file
    credentials of its own, and those were refused.
    """
    document = await async_load_json_object_fixture(hass, "gbfs/v3/gbfs.json", DOMAIN)
    for feed in document["data"]["feeds"]:
        if feed["name"] == "system_information":
            feed["url"] = feed["url"].replace("https://", "https://feed:own@")
    aioclient_mock.get(V3_URL, json=document)
    aioclient_mock.get(SYSTEM_INFORMATION_URL, status=HTTPStatus.UNAUTHORIZED)
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: V3_URL.replace("https://", "https://rider:secret@")},
    )
    assert result["errors"] == {"base": "file_credentials_refused"}
    sent = {str(url): headers for _, url, _, headers in aioclient_mock.mock_calls}
    assert sent[SYSTEM_INFORMATION_URL]["Authorization"] == encode_basic_auth(
        "feed", "own"
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_credentials_not_sent_to_another_origin(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a file at another origin than the URL's gets no credentials.

    Its refusal says the credentials couldn't go there.
    """
    aioclient_mock.get(MIRROR_URL, text=load_fixture("gbfs/v3/gbfs.json", DOMAIN))
    aioclient_mock.get(SYSTEM_INFORMATION_URL, status=HTTPStatus.UNAUTHORIZED)
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MIRROR_URL.replace("https://", "https://user:secret@")},
    )
    assert result["errors"] == {"base": "credentials_not_sent"}
    sent = {str(url): headers for _, url, _, headers in aioclient_mock.mock_calls}
    assert sent[MIRROR_URL]["Authorization"] == encode_basic_auth("user", "secret")
    assert "Authorization" not in (sent[SYSTEM_INFORMATION_URL] or {})


@pytest.mark.usefixtures("mock_dockless_feed", "mock_setup_entry")
async def test_user_flow_dockless(hass: HomeAssistant) -> None:
    """Test a system with only free-floating vehicles can be added."""
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DOCKLESS_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example Scooters"
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL}
    assert result["result"].unique_id == "example_scooters"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_dockless_v2(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a 2.x system listing only free_bike_status can be added."""
    mock_feed(aioclient_mock, "v2_dockless")
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V2_DOCKLESS_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V2_DOCKLESS_URL}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_seasonal_system(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a system listing stations is added though it has none right now."""
    await serve_edited_feed(
        hass,
        aioclient_mock,
        {"station_information": lambda doc: doc["data"].update(stations=[])},
    )
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


def _serve_dockless_without_vehicles(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve a dockless system whose required vehicle file answers 404."""
    # Registered first, so it wins over the fixture mock of the same URL.
    aioclient_mock.get(
        f"{BASE_URL}/v3_dockless/vehicle_status.json", status=HTTPStatus.NOT_FOUND
    )
    mock_feed(aioclient_mock, "v3_dockless")


def _serve_v2_without_stations(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve a v2 system, which also lists free_bike_status, failing stations."""
    # Registered first, so it wins over the fixture mock of the same URL.
    aioclient_mock.get(
        f"{BASE_URL}/v2/station_information.json",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    mock_feed(aioclient_mock, "v2")


EMPTY_URL = f"{BASE_URL}/empty/gbfs.json"


def _serve_empty(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve a system that publishes neither stations nor vehicles."""
    aioclient_mock.get(
        EMPTY_URL,
        json={
            "last_updated": "2026-11-05T12:00:00Z",
            "ttl": 0,
            "version": "3.0",
            "data": {
                "feeds": [
                    {
                        "name": "system_information",
                        "url": f"{BASE_URL}/v3/system_information.json",
                    }
                ]
            },
        },
    )
    aioclient_mock.get(
        f"{BASE_URL}/v3/system_information.json",
        text=load_fixture("gbfs/v3/system_information.json", DOMAIN),
    )


SYSTEM_INFORMATION_URL = f"{BASE_URL}/v3/system_information.json"

URL_ERROR_CASES = [
    pytest.param(
        "http://[::1",
        lambda m: None,
        "invalid_url",
        id="malformed_url",
    ),
    pytest.param(
        "ftp://gbfs.example.com/gbfs.json",
        lambda m: None,
        "invalid_url",
        id="invalid_url",
    ),
    pytest.param(
        # Basic auth can't carry a colon in the user-id.
        "https://us%3Aer:pw@gbfs.example.com/gbfs.json",
        lambda m: None,
        "invalid_url",
        id="unsendable_credentials",
    ),
    pytest.param(
        V3_URL,
        lambda m: m.get(V3_URL, exc=ClientError()),
        "cannot_connect",
        id="cannot_connect",
    ),
    pytest.param(
        V3_URL,
        lambda m: m.get(V3_URL, text="not json"),
        "invalid_feed",
        id="invalid_feed",
    ),
    pytest.param(EMPTY_URL, _serve_empty, "no_data", id="no_data"),
    pytest.param(
        V3_URL,
        lambda m: m.get(V3_URL, status=HTTPStatus.UNAUTHORIZED),
        "authentication_required",
        id="unauthorized",
    ),
    pytest.param(
        V3_URL,
        lambda m: m.get(V3_URL, status=HTTPStatus.FORBIDDEN),
        "authentication_required",
        id="forbidden",
    ),
    pytest.param(
        V3_URL.replace("https://", "https://user:secret@"),
        lambda m: m.get(V3_URL, status=HTTPStatus.UNAUTHORIZED),
        "credentials_refused",
        id="credentials_refused",
    ),
    pytest.param(
        V3_URL.replace("https://", "https://user:secret@"),
        lambda m: m.get(V3_URL, status=HTTPStatus.FORBIDDEN),
        "credentials_refused",
        id="credentials_forbidden",
    ),
    pytest.param(
        # A file gbfs.json lists, at its origin, refusing them.
        V3_URL.replace("https://", "https://user:secret@"),
        lambda m: (
            m.get(SYSTEM_INFORMATION_URL, status=HTTPStatus.UNAUTHORIZED),
            mock_feed(m, "v3"),
        ),
        "credentials_refused",
        id="credentials_refused_by_a_listed_file",
    ),
    pytest.param(
        # The mirror's gbfs.json lists files at another origin, which the
        # credentials of the mirror's URL don't go to.
        MIRROR_URL.replace("https://", "https://user:secret@"),
        lambda m: (
            m.get(MIRROR_URL, text=load_fixture("gbfs/v3/gbfs.json", DOMAIN)),
            m.get(SYSTEM_INFORMATION_URL, status=HTTPStatus.UNAUTHORIZED),
        ),
        "credentials_not_sent",
        id="refused_at_another_origin",
    ),
    pytest.param(
        # Nor through a redirect to another origin.
        V3_URL.replace("https://", "https://user:secret@"),
        lambda m: (
            m.get(
                V3_URL,
                status=HTTPStatus.FOUND,
                headers={"Location": "https://cdn.example.com/v3/gbfs.json"},
            ),
            m.get(
                "https://cdn.example.com/v3/gbfs.json",
                status=HTTPStatus.UNAUTHORIZED,
            ),
        ),
        "credentials_not_sent",
        id="redirected_to_another_origin",
    ),
    *(
        pytest.param(
            # The same with the scheme's default port named in the URL, which
            # the refused URL the library gives leaves out.
            url,
            lambda m, url=url: (
                m.get(
                    url.replace("user:secret@", ""),
                    status=HTTPStatus.FOUND,
                    headers={"Location": "https://cdn.example.com/v3/gbfs.json"},
                ),
                m.get(
                    "https://cdn.example.com/v3/gbfs.json",
                    status=HTTPStatus.UNAUTHORIZED,
                ),
            ),
            "credentials_not_sent",
            id=f"redirected_to_another_origin_from_port_{port}",
        )
        for port, url in (
            (443, "https://user:secret@gbfs.example.com:443/v3/gbfs.json"),
            (80, "http://user:secret@gbfs.example.com:80/v3/gbfs.json"),
        )
    ),
    pytest.param(
        V2_URL,
        _serve_v2_without_stations,
        "cannot_connect",
        id="listed_station_file_failing",
    ),
    pytest.param(
        DOCKLESS_URL,
        _serve_dockless_without_vehicles,
        "cannot_connect",
        id="listed_vehicle_file_missing",
    ),
]


# Any failure in the request itself is a connection error; an unexpected
# error comes from reading the system once it was fetched.
def _unexpected_error() -> Any:
    return patch(
        "aiomobilitydatabase.feeds.GbfsFeedHandle.get_system_info",
        side_effect=RuntimeError,
    )


@pytest.mark.parametrize(("url", "serve", "error"), URL_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    url: str,
    serve: Callable[[AiohttpClientMocker], None],
    error: str,
) -> None:
    """Test errors are shown and the flow recovers."""
    serve(aioclient_mock)
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


INVALID_URL_CASES = [
    pytest.param("http://[::1", "the URL doesn't parse", id="malformed_url"),
    pytest.param(
        "ftp://gbfs.example.com/gbfs.json", "unsupported URL scheme", id="ftp"
    ),
    pytest.param(
        "https://us%3Aer:pw@gbfs.example.com/gbfs.json",
        "the URL's user-id holds a colon",
        id="unsendable_credentials",
    ),
]


@pytest.mark.parametrize(("url", "problem"), INVALID_URL_CASES)
async def test_user_flow_invalid_url_says_why(
    hass: HomeAssistant, url: str, problem: str
) -> None:
    """Test a URL no request can be made to is refused with the reason."""
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url}
    )
    assert result["errors"] == {"base": "invalid_url"}
    assert result["description_placeholders"] == {"problem": problem}


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_user_flow_unexpected_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an unexpected error is shown and the flow recovers."""
    result = await start_gbfs_url_flow(hass)
    with _unexpected_error():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: V3_URL}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert "Unexpected exception reading a GBFS system" in caplog.text

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a system can only be added once."""
    mock_config_entry.add_to_hass(hass)
    result = await start_gbfs_url_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("init_integration")
async def test_reconfigure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test moving a loaded system to a new discovery URL reloads it.

    The URL is read and kept without surrounding whitespace.
    """
    aioclient_mock.get(
        MIRROR_URL,
        text=await async_load_fixture(hass, "gbfs/v3/gbfs.json", DOMAIN),
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_URL) == V3_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: f" {MIRROR_URL} "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_FEED_TYPE: FeedType.GBFS,
        CONF_URL: MIRROR_URL,
    }
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_reconfigure_retrying_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring an entry whose setup failed reloads it."""
    aioclient_mock.get(V3_URL, exc=ClientError())
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3")
    aioclient_mock.get(
        MIRROR_URL, text=await async_load_fixture(hass, "gbfs/v3/gbfs.json", DOMAIN)
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: MIRROR_URL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_FEED_TYPE: FeedType.GBFS,
        CONF_URL: MIRROR_URL,
    }
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(("url", "serve", "error"), URL_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    url: str,
    serve: Callable[[AiohttpClientMocker], None],
    error: str,
) -> None:
    """Test errors are shown while reconfiguring and the flow recovers."""
    mock_config_entry.add_to_hass(hass)
    serve(aioclient_mock)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    mock_feed(aioclient_mock, "v3")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.parametrize(("url", "problem"), INVALID_URL_CASES)
async def test_reconfigure_invalid_url_says_why(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, url: str, problem: str
) -> None:
    """Test reconfiguring to a URL no request can be made to says why."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url}
    )
    assert result["errors"] == {"base": "invalid_url"}
    assert result["description_placeholders"] == {"problem": problem}


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_reconfigure_unexpected_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an unexpected error while reconfiguring is shown and recovers."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    with _unexpected_error():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: V3_URL}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V3_URL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_v3_feed", "mock_setup_entry")
async def test_reconfigure_other_system(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a URL for a different system is refused."""
    mock_config_entry.add_to_hass(hass)
    mock_feed(aioclient_mock, "v2")
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: V2_URL}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data == {CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL}


@pytest.mark.usefixtures("init_integration")
async def test_add_station(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test stations are offered closest first and added as subentries."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert [option["value"] for option in options] == ["s2", "s3"]
    assert options[0]["label"] == "Park Ave & 2nd St (1.4 km NW)"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "s2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Park Ave & 2nd St"
    assert result["data"] == {CONF_STATION_ID: "s2"}
    assert result["unique_id"] == "s2"


def _without_station(station_id: str) -> Callable[[dict[str, Any]], None]:
    def edit(document: dict[str, Any]) -> None:
        document["data"]["stations"] = [
            station
            for station in document["data"]["stations"]
            if station["station_id"] != station_id
        ]

    return edit


def _with_station(station_id: str) -> Callable[[dict[str, Any]], None]:
    def edit(document: dict[str, Any]) -> None:
        document["data"]["stations"].append(
            {"station_id": station_id, "name": station_id, "lat": 40.9, "lon": -74.2}
        )

    return edit


def _with_address(station_id: str, address: str) -> Callable[[dict[str, Any]], None]:
    def edit(document: dict[str, Any]) -> None:
        for station in document["data"]["stations"]:
            if station["station_id"] == station_id:
                station["address"] = address

    return edit


@pytest.mark.parametrize(
    ("units", "labels"),
    [
        pytest.param(
            METRIC_SYSTEM,
            {
                "s1": "Main St & 1st Ave (0.0 km)",
                "s5": "Corner (0.0 km)",
                "s6": "Kiosk (0.1 km NW)",
                "s2": "Park Ave & 2nd St · 200 Park Ave (1.4 km NW)",
                "s3": "River Rd (14.0 km NW)",
                "s4": "Depot · 9 Yard Rd",
            },
            id="metric",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {
                "s1": "Main St & 1st Ave (0.0 mi)",
                "s5": "Corner (0.0 mi)",
                "s6": "Kiosk (0.0 mi)",
                "s2": "Park Ave & 2nd St · 200 Park Ave (0.9 mi NW)",
                "s3": "River Rd (8.7 mi NW)",
                "s4": "Depot · 9 Yard Rd",
            },
            id="us_customary",
        ),
    ],
)
async def test_add_station_labels_and_title(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    units: UnitSystem,
    labels: dict[str, str],
) -> None:
    """Test stations show their address and distance and direction from home.

    A station at or near home (its distance rounds to 0.0) has no
    direction, one without a position is listed
    last with no distance, and the added station is named after its name
    and address.
    """
    hass.config.units = units

    def edit(document: dict[str, Any]) -> None:
        _with_address("s2", "200 Park Ave, New York, NY")(document)
        document["data"]["stations"].append(
            {
                "station_id": "s4",
                "name": [{"text": "Depot", "language": "en"}],
                "address": "9 Yard Rd",
            }
        )
        # About 28 m from home: rounds to 0.0, so no direction either.
        document["data"]["stations"].append(
            {
                "station_id": "s5",
                "name": [{"text": "Corner", "language": "en"}],
                "lat": 40.7002,
                "lon": -74.0002,
            }
        )
        # About 70 m from home: 0.1 km but 0.0 mi, so a direction in metric
        # only: the rule reads the distance as shown in the user's units.
        document["data"]["stations"].append(
            {
                "station_id": "s6",
                "name": [{"text": "Kiosk", "language": "en"}],
                "lat": 40.7005,
                "lon": -74.0005,
            }
        )

    await serve_edited_feed(hass, aioclient_mock, {"station_information": edit})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_STATION), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert [option["value"] for option in options] == [
        "s1",
        "s5",
        "s6",
        "s2",
        "s3",
        "s4",
    ]
    assert {option["value"]: option["label"] for option in options} == labels

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "s2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Park Ave & 2nd St · 200 Park Ave"
    assert result["data"] == {CONF_STATION_ID: "s2"}
    assert result["unique_id"] == "s2"


@pytest.mark.usefixtures("init_integration")
async def test_add_station_removed_from_feed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a station that left the feed after the form was shown is refused."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert [option["value"] for option in options] == ["s2", "s3"]

    await serve_edited_feed(
        hass,
        aioclient_mock,
        {
            "station_information": _without_station("s2"),
            "station_status": _without_station("s2"),
        },
    )
    freezer.tick(STATION_INFORMATION_TTL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "s2"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "station_not_found"}
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert [option["value"] for option in options] == ["s3"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STATION_ID: "s3"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("edits", "stations"),
    [
        pytest.param(
            {"station_information": _with_station("s4")},
            ["s1", "s2", "s3", "s4"],
            id="added",
        ),
        pytest.param(
            {"station_information": _without_station("s3")},
            ["s1", "s2"],
            id="removed",
        ),
    ],
)
async def test_add_station_picker_without_subentries(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    edits: dict[str, Callable[[dict[str, Any]], None]],
    stations: list[str],
) -> None:
    """Test the picker follows the feed although no entity is polling it."""
    mock_feed(aioclient_mock, "v3")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="example_bikes",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: V3_URL},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await serve_edited_feed(hass, aioclient_mock, edits)
    freezer.tick(STATION_INFORMATION_TTL)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_STATION), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert sorted(option["value"] for option in options) == stations


@pytest.mark.usefixtures("init_integration")
async def test_add_station_cannot_connect(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the flow aborts when the feed can't be refreshed."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE_URL}/v3/station_status.json", exc=ClientError())

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_add_station_entry_not_loaded(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test stations can't be added while the system isn't loaded."""
    aioclient_mock.get(V3_URL, exc=ClientError())
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


WORK_ZONE = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ZoneEntityStateAttribute.RADIUS: 500,
    ATTR_FRIENDLY_NAME: "Work",
}
OFFICE = {CONF_LATITUDE: 40.71, CONF_LONGITUDE: -74.01, CONF_RADIUS: 250}
WORK_AREA = {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 500}


async def _start_area_flow(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_AREA), context={"source": SOURCE_USER}
    )


async def _answer_map(hass: HomeAssistant, result: Any, shown: bool = False) -> Any:
    """Answer the map step that ends adding or changing an area."""
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "map"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_SHOW_ON_MAP: shown}
    )


async def test_add_area_following_a_zone(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test an area that follows a zone, with the radius chosen, not the zone's."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    result = await _start_area_flow(hass, init_dockless)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["tracker", "location"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.work", CONF_RADIUS: 800}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Work (800 m)"
    assert result["data"] == {
        CONF_ENTITY_ID: "zone.work",
        CONF_RADIUS: 800,
        CONF_SHOW_ON_MAP: False,
    }
    assert result["unique_id"] == "zone.work,800"


async def test_add_area_from_location(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test an area at a spot on the map, starting at home."""
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    assert result["step_id"] == "location"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_LOCATION) == {
        CONF_LATITUDE: 40.7,
        CONF_LONGITUDE: -74.0,
        CONF_RADIUS: 500,
    }

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Office", CONF_LOCATION: OFFICE}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Office"
    assert result["data"] == {**OFFICE, CONF_SHOW_ON_MAP: False}
    assert result["unique_id"] == "40.71000,-74.01000,250"


async def test_add_area_from_location_without_radius(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test a spot sent without a radius gets the default one."""
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Office",
            CONF_LOCATION: {CONF_LATITUDE: 40.71, CONF_LONGITUDE: -74.01},
        },
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**OFFICE, CONF_RADIUS: 500, CONF_SHOW_ON_MAP: False}
    assert result["unique_id"] == "40.71000,-74.01000,500"


@pytest.mark.parametrize("radius", [0, -5, "nan", "inf"])
async def test_add_area_from_location_with_bad_radius(
    hass: HomeAssistant, init_dockless: MockConfigEntry, radius: float | str
) -> None:
    """Test a radius that isn't a finite number above 0 is refused."""
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Office", CONF_LOCATION: {**OFFICE, CONF_RADIUS: radius}},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"
    assert result["errors"] == {CONF_LOCATION: "invalid_radius"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_NAME) == "Office"
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Office", CONF_LOCATION: OFFICE}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("init_integration")
async def test_add_area_without_vehicles(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a system that publishes no vehicles offers no areas."""
    result = await _start_area_flow(hass, mock_config_entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_vehicles"


async def test_add_area_entry_not_loaded(
    hass: HomeAssistant, dockless_entry: MockConfigEntry
) -> None:
    """Test areas wait for the system to load."""
    dockless_entry.add_to_hass(hass)
    result = await _start_area_flow(hass, dockless_entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


def _area(
    subentry_id: str, title: str, data: dict[str, Any], unique_id: str
) -> ConfigSubentryDataWithId:
    return ConfigSubentryDataWithId(
        data=data,
        subentry_id=subentry_id,
        subentry_type=SUBENTRY_TYPE_AREA,
        title=title,
        unique_id=unique_id,
    )


def _work_area() -> ConfigSubentryDataWithId:
    return _area("area_work", "Work (500 m)", WORK_AREA, "zone.work,500")


async def _setup_dockless_with(
    hass: HomeAssistant, areas: list[ConfigSubentryDataWithId]
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: DOCKLESS_URL},
        subentries_data=areas,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_add_area_twice(hass: HomeAssistant) -> None:
    """Test the same zone and radius can't be added twice."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    entry = await _setup_dockless_with(hass, [_work_area()])
    result = await _start_area_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], WORK_AREA
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_move_location_area(hass: HomeAssistant) -> None:
    """Test a location area is moved by reconfiguring it."""
    entry = await _setup_dockless_with(
        hass, [_area("area_office", "Office", OFFICE, "40.71000,-74.01000,250")]
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_office")
    assert result["step_id"] == "move"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_NAME) == "Office"
    assert get_schema_suggested_value(schema, CONF_LOCATION) == OFFICE

    moved = {CONF_LATITUDE: 40.72, CONF_LONGITUDE: -74.0, CONF_RADIUS: 300}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "New office", CONF_LOCATION: moved}
    )
    assert result["step_id"] == "map"
    # An area saved before the map existed counts as not shown.
    assert result["data_schema"]({}) == {CONF_SHOW_ON_MAP: False}
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    subentry = entry.subentries["area_office"]
    assert subentry.title == "New office"
    assert dict(subentry.data) == {**moved, CONF_SHOW_ON_MAP: False}
    assert subentry.unique_id == "40.72000,-74.00000,300"
    # The update listener reloaded the system.
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_move_location_area_keeps_its_radius(hass: HomeAssistant) -> None:
    """Test a spot moved without a radius keeps the area's radius."""
    entry = await _setup_dockless_with(
        hass, [_area("area_office", "Office", OFFICE, "40.71000,-74.01000,250")]
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_office")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Office",
            CONF_LOCATION: {CONF_LATITUDE: 40.72, CONF_LONGITUDE: -74.0},
        },
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.subentries["area_office"].data) == {
        CONF_LATITUDE: 40.72,
        CONF_LONGITUDE: -74.0,
        CONF_RADIUS: OFFICE[CONF_RADIUS],
        CONF_SHOW_ON_MAP: False,
    }
    assert entry.subentries["area_office"].unique_id == "40.72000,-74.00000,250"


@pytest.mark.usefixtures("mock_dockless_feed")
@pytest.mark.parametrize("radius", [0, -5, "nan", "inf"])
async def test_move_location_area_to_bad_radius(
    hass: HomeAssistant, radius: float | str
) -> None:
    """Test moving an area can't give it a radius that isn't a finite number > 0."""
    entry = await _setup_dockless_with(
        hass, [_area("area_office", "Office", OFFICE, "40.71000,-74.01000,250")]
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_office")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Office", CONF_LOCATION: {**OFFICE, CONF_RADIUS: radius}},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "move"
    assert result["errors"] == {CONF_LOCATION: "invalid_radius"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_NAME) == "Office"
    )
    assert dict(entry.subentries["area_office"].data) == OFFICE


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_move_location_area_onto_another(hass: HomeAssistant) -> None:
    """Test a location area can't be moved onto another area."""
    home = {CONF_LATITUDE: 40.7, CONF_LONGITUDE: -74.0, CONF_RADIUS: 500}
    entry = await _setup_dockless_with(
        hass,
        [
            _area("area_office", "Office", OFFICE, "40.71000,-74.01000,250"),
            _area("area_home", "Home", home, "40.70000,-74.00000,500"),
        ],
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_office")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Office", CONF_LOCATION: home}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_rename_location_area(hass: HomeAssistant) -> None:
    """Test renaming a map area without moving it isn't a collision."""
    entry = await _setup_dockless_with(
        hass, [_area("area_office", "Office", OFFICE, "40.71000,-74.01000,250")]
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_office")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "HQ", CONF_LOCATION: OFFICE}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["area_office"]
    assert subentry.title == "HQ"
    assert dict(subentry.data) == {**OFFICE, CONF_SHOW_ON_MAP: False}


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_zone_area(hass: HomeAssistant) -> None:
    """Test an area following a zone can follow another, with another radius."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    hass.states.async_set("zone.depot", "0", {**WORK_ZONE, ATTR_FRIENDLY_NAME: "Depot"})
    entry = await _setup_dockless_with(hass, [_work_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_work")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ENTITY_ID) == "zone.work"
    assert get_schema_suggested_value(schema, CONF_RADIUS) == 500

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.depot", CONF_RADIUS: 900}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["area_work"]
    assert subentry.title == "Depot (900 m)"
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "zone.depot",
        CONF_RADIUS: 900,
        CONF_SHOW_ON_MAP: False,
    }
    assert subentry.unique_id == "zone.depot,900"


async def test_add_area_following_a_zone_without_a_position(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test a zone without a position is refused: it won't get one by moving."""
    hass.states.async_set("zone.nowhere", "0", {ZoneEntityStateAttribute.RADIUS: 100})
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.nowhere", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    assert result["errors"] == {CONF_ENTITY_ID: "zone_unplaceable"}


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_add_area_following_a_zone_without_vehicles(
    hass: HomeAssistant,
) -> None:
    """Test an area takes a zone with no vehicles inside: vehicles move."""
    hass.states.async_set(
        "zone.far", "0", {**WORK_ZONE, EntityStateAttribute.LATITUDE: 10.0}
    )
    entry = await _setup_dockless_with(hass, [])
    result = await _start_area_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.far", CONF_RADIUS: 500}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_zone_area_to_missing_zone(hass: HomeAssistant) -> None:
    """Test an area following a zone can't follow a zone that doesn't exist."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    entry = await _setup_dockless_with(hass, [_work_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_work")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "zone.gone", CONF_RADIUS: 500}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    assert result["errors"] == {CONF_ENTITY_ID: "entity_not_found"}
    assert dict(entry.subentries["area_work"].data) == WORK_AREA


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_zone_area_to_zone_of_another_area(hass: HomeAssistant) -> None:
    """Test an area can't take the zone and radius another area follows."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    hass.states.async_set("zone.depot", "0", {**WORK_ZONE, ATTR_FRIENDLY_NAME: "Depot"})
    depot = {CONF_ENTITY_ID: "zone.depot", CONF_RADIUS: 500}
    entry = await _setup_dockless_with(
        hass,
        [_work_area(), _area("area_depot", "Depot (500 m)", depot, "zone.depot,500")],
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_work")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], depot
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(entry.subentries["area_work"].data) == WORK_AREA
    assert entry.subentries["area_work"].unique_id == "zone.work,500"


@pytest.mark.usefixtures("init_integration")
async def test_add_station_not_hidden_by_area(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an area whose unique id equals a station's id doesn't hide it."""
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({CONF_ENTITY_ID: "zone.s2", CONF_RADIUS: 500}),
            subentry_type=SUBENTRY_TYPE_AREA,
            title="Odd",
            unique_id="s2",
        ),
    )
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    options = result["data_schema"].schema[CONF_STATION_ID].config["options"]
    assert [option["value"] for option in options] == ["s2", "s3"]


async def test_add_station_without_stations(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test a system without stations offers none."""
    result = await hass.config_entries.subentries.async_init(
        (init_dockless.entry_id, SUBENTRY_TYPE_STATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_stations"


ALEX = {
    EntityStateAttribute.LATITUDE: 40.7,
    EntityStateAttribute.LONGITUDE: -74.0,
    ATTR_FRIENDLY_NAME: "Alex",
}
ALEX_AREA = {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: 300}


def _alex_area(subentry_id: str = "area_alex") -> ConfigSubentryDataWithId:
    return _area(subentry_id, "Alex (300 m)", ALEX_AREA, "person.alex,300")


async def test_add_area_following_a_tracker(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test an area that follows a person, with the radius chosen."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    result = await _start_area_flow(hass, init_dockless)
    assert result["menu_options"] == ["tracker", "location"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracker"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_RADIUS) == 500

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], ALEX_AREA
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Alex (300 m)"
    assert result["data"] == {**ALEX_AREA, CONF_SHOW_ON_MAP: False}
    assert result["unique_id"] == "person.alex,300"


async def test_add_area_following_a_missing_tracker(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test a tracker that doesn't exist is refused."""
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.gone", CONF_RADIUS: 300}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "entity_not_found"}


async def test_add_area_following_a_tracker_with_bad_radius(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test a radius that isn't a number above 0 is refused."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: float("nan")}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_RADIUS: "invalid_radius"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], ALEX_AREA
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_add_area_following_a_tracker_twice(hass: HomeAssistant) -> None:
    """Test the same tracker and radius can't be added twice."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await _start_area_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], ALEX_AREA
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_tracker_of_tracker_area(hass: HomeAssistant) -> None:
    """Test a tracker area can follow another tracker with another radius."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    hass.states.async_set(
        "device_tracker.phone", "not_home", {**ALEX, ATTR_FRIENDLY_NAME: "Phone"}
    )
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_ENTITY_ID) == "person.alex"
    assert get_schema_suggested_value(schema, CONF_RADIUS) == 300

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 800}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["area_alex"]
    assert subentry.title == "Phone (800 m)"
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "device_tracker.phone",
        CONF_RADIUS: 800,
        CONF_SHOW_ON_MAP: False,
    }
    assert subentry.unique_id == "device_tracker.phone,800"


@pytest.mark.parametrize(
    ("radius", "title", "unique_id"),
    [
        pytest.param(300.4, "Alex (300 m)", "person.alex,300", id="same_rounded"),
        pytest.param(800, "Alex (800 m)", "person.alex,800", id="new_radius"),
    ],
)
@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_radius_of_tracker_area(
    hass: HomeAssistant, radius: float, title: str, unique_id: str
) -> None:
    """Test only the radius of a tracker area can be changed."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: radius}
    )
    result = await _answer_map(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["area_alex"]
    assert subentry.title == title
    assert dict(subentry.data) == {
        CONF_ENTITY_ID: "person.alex",
        CONF_RADIUS: radius,
        CONF_SHOW_ON_MAP: False,
    }
    assert subentry.unique_id == unique_id


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_tracker_to_missing_tracker(hass: HomeAssistant) -> None:
    """Test a tracker area can't follow a tracker that doesn't exist."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.gone", CONF_RADIUS: 300}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    assert result["errors"] == {CONF_ENTITY_ID: "entity_not_found"}
    assert dict(entry.subentries["area_alex"].data) == ALEX_AREA


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_tracker_area_to_bad_radius(hass: HomeAssistant) -> None:
    """Test a tracker area's radius can't become one that isn't above 0."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: "person.alex", CONF_RADIUS: float("nan")}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "change_tracker"
    assert result["errors"] == {CONF_RADIUS: "invalid_radius"}
    assert dict(entry.subentries["area_alex"].data) == ALEX_AREA


@pytest.mark.usefixtures("mock_dockless_feed")
async def test_change_tracker_to_configured_tracker(hass: HomeAssistant) -> None:
    """Test a tracker area can't take another area's tracker and radius."""
    hass.states.async_set("person.alex", "not_home", ALEX)
    hass.states.async_set(
        "device_tracker.phone", "not_home", {**ALEX, ATTR_FRIENDLY_NAME: "Phone"}
    )
    phone = {CONF_ENTITY_ID: "device_tracker.phone", CONF_RADIUS: 800}
    entry = await _setup_dockless_with(
        hass,
        [
            _alex_area(),
            _area("area_phone", "Phone (800 m)", phone, "device_tracker.phone,800"),
        ],
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], phone
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(entry.subentries["area_alex"].data) == ALEX_AREA
    assert entry.subentries["area_alex"].unique_id == "person.alex,300"


ALEX_TRACKERS = [
    "device_tracker.alex_300_m_2nd_closest_vehicle",
    "device_tracker.alex_300_m_3rd_closest_vehicle",
    "device_tracker.alex_300_m_closest_vehicle",
]


def _tracker_selector_config(result: Any) -> Any:
    """Return the config of the tracker step's entity selector."""
    return next(
        value.config
        for key, value in result["data_schema"].schema.items()
        if key == CONF_ENTITY_ID
    )


async def _start_tracker_step(
    hass: HomeAssistant, entry: MockConfigEntry, step_id: str
) -> Any:
    """Open the add flow's tracker step, or change_tracker of Alex's area."""
    if step_id == "tracker":
        result = await _start_area_flow(hass, entry)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "tracker"}
        )
    else:
        result = await entry.start_subentry_reconfigure_flow(hass, "area_alex")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    return result


@pytest.mark.parametrize("step_id", ["tracker", "change_tracker"])
@pytest.mark.usefixtures("mock_dockless_feed")
async def test_tracker_step_leaves_out_closest_vehicle_trackers(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, step_id: str
) -> None:
    """Test an area isn't offered the closest-vehicle trackers, its own included.

    Even the disabled ones, which could be enabled. Every other person,
    device tracker and zone is offered.
    """
    hass.states.async_set("person.alex", "not_home", ALEX)
    entity_registry.async_get_or_create(DEVICE_TRACKER_DOMAIN, "other", "phone")
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await _start_tracker_step(hass, entry, step_id)
    config = _tracker_selector_config(result)
    assert config["domain"] == [PERSON_DOMAIN, DEVICE_TRACKER_DOMAIN, ZONE_DOMAIN]
    assert config["exclude_entities"] == ALEX_TRACKERS


@pytest.mark.parametrize("step_id", ["tracker", "change_tracker"])
@pytest.mark.usefixtures("mock_dockless_feed")
async def test_closest_vehicle_tracker_refused(
    hass: HomeAssistant, step_id: str
) -> None:
    """Test an area can't follow a closest-vehicle tracker the picker offered.

    Such as one of an area added while the step was open.
    """
    hass.states.async_set("person.alex", "not_home", ALEX)
    entry = await _setup_dockless_with(hass, [_alex_area()])
    result = await _start_tracker_step(hass, entry, step_id)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(HOME_AREA),
            subentry_type=SUBENTRY_TYPE_AREA,
            title="Near home",
            unique_id="near_home",
        ),
    )
    await hass.async_block_till_done()
    closest = "device_tracker.near_home_closest_vehicle"
    assert hass.states.get(closest) is not None

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: closest, CONF_RADIUS: 300}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {CONF_ENTITY_ID: "excluded_tracker"}
    assert closest in _tracker_selector_config(result)["exclude_entities"]
    assert dict(entry.subentries["area_alex"].data) == ALEX_AREA


async def test_add_area_shown_on_map(
    hass: HomeAssistant, init_dockless: MockConfigEntry
) -> None:
    """Test the map step, off by default, keeps the choice in the area's data."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    result = await _start_area_flow(hass, init_dockless)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "tracker"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], WORK_AREA
    )
    assert result["step_id"] == "map"
    assert result["data_schema"]({}) == {CONF_SHOW_ON_MAP: False}

    result = await _answer_map(hass, result, shown=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**WORK_AREA, CONF_SHOW_ON_MAP: True}
    assert result["unique_id"] == "zone.work,500"


@pytest.mark.usefixtures("mock_dockless_feed")
@pytest.mark.parametrize(
    ("data", "unique_id", "answer"),
    [
        (
            OFFICE,
            "40.71000,-74.01000,250",
            {CONF_NAME: "Office", CONF_LOCATION: OFFICE},
        ),
        (WORK_AREA, "zone.work,500", WORK_AREA),
        (ALEX_AREA, "person.alex,300", ALEX_AREA),
    ],
    ids=["map_spot", "zone", "tracker"],
)
async def test_change_area_starts_from_its_map_choice(
    hass: HomeAssistant,
    data: dict[str, Any],
    unique_id: str,
    answer: dict[str, Any],
) -> None:
    """Test changing an area shown on the map starts the map step checked."""
    hass.states.async_set("zone.work", "0", WORK_ZONE)
    hass.states.async_set("person.alex", "not_home", ALEX)
    shown = {**data, CONF_SHOW_ON_MAP: True}
    entry = await _setup_dockless_with(
        hass, [_area("area_x", "Area", shown, unique_id)]
    )
    result = await entry.start_subentry_reconfigure_flow(hass, "area_x")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], answer
    )
    assert result["step_id"] == "map"
    assert result["data_schema"]({}) == {CONF_SHOW_ON_MAP: True}

    result = await _answer_map(hass, result, shown=False)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert dict(entry.subentries["area_x"].data) == {
        **data,
        CONF_SHOW_ON_MAP: False,
    }
