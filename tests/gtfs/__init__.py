"""Tests for GTFS feeds."""

from collections.abc import Mapping
import io
from types import MappingProxyType
from typing import Any
import zipfile

from google.transit import gtfs_realtime_pb2
from pytest_homeassistant.common import get_fixture_path
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
    mock_stream,
)
from yarl import URL

from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import (
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigFlowResult,
    ConfigSubentry,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant

from custom_components.mobility_data.const import (
    CONF_FEED_TYPE,
    CONF_TITLE,
    DOMAIN,
    FeedType,
)
from custom_components.mobility_data.gtfs.const import (
    CONF_API_KEY_URL,
    CONF_FEED_ID,
    CONF_NEEDS_API_KEY,
)

# The catalog's hosted copy of mdb-1's latest dataset (feeds_v2.csv).
LATEST_URL = "https://files.mobilitydatabase.org/mdb-1/latest.zip"
# A schedule added by its URL.
STATIC_URL = "https://transit.example.com/gtfs.zip"
# The service alerts of mdb-1 (mdb-2 in feeds_v2.csv), which take an API key
# as the query parameter "key"; also a service alerts URL added by hand.
ALERTS_URL = "https://transit.example.com/alerts.pb"

# Places in the fixture feed (America/Chicago): Main St (stop S1), Central
# Station (platforms C1 and C2, 700 m from Main St), Depot (stop S2, 2.8 km
# away) and the two hospital stops, which only on-demand service serves.
MAIN_ST = (41.0, -87.0)
CENTRAL = (41.005, -87.005)
DEPOT = (41.02, -87.02)
HOSPITAL = (41.01, -87.035)


def gtfs_zip(replace: Mapping[str, str] | None = None) -> bytes:
    """Return the GTFS-Flex fixture feed as a zip, the same bytes every run.

    ``replace`` maps file names to the contents they get instead.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(
            path
            for path in get_fixture_path("gtfs/flex", DOMAIN).iterdir()
            if path.suffix in {".txt", ".geojson"}
        ):
            info = zipfile.ZipInfo(path.name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            content = (replace or {}).get(path.name)
            archive.writestr(
                info, path.read_bytes() if content is None else content.encode()
            )
    return buffer.getvalue()


def alerts_message(*headers: str) -> bytes:
    """Return a GTFS Realtime message with an alert of each header."""
    message = gtfs_realtime_pb2.FeedMessage()
    message.header.gtfs_realtime_version = "2.0"
    for index, header in enumerate(headers):
        entity = message.entity.add(id=f"alert-{index}")
        entity.alert.header_text.translation.add(text=header)
    return message.SerializeToString()


class StreamedResponse(AiohttpClientMockResponse):
    """A mocked download read in chunks, as the library reads a schedule.

    The mocker's own response makes a new stream on every read of
    ``content``, so a chunked read would never end, and it has no
    ``content_length``.
    """

    def __init__(
        self, method: str, url: URL, body: bytes, headers: Mapping[str, str] | None
    ) -> None:
        """Keep one stream of the body."""
        super().__init__(method, url, response=body, headers=headers)
        self._stream = mock_stream(body)

    @property
    def content(self) -> Any:
        """Return the stream of the body."""
        return self._stream

    @property
    def content_length(self) -> int:
        """Return the length of the body."""
        return len(self.response)


def serve_schedule(
    aioclient_mock: AiohttpClientMocker,
    url: str,
    body: bytes | None = None,
    *,
    etag: str | None = None,
) -> None:
    """Serve a schedule zip, the fixture feed unless given, and its HEAD.

    The library asks HEAD for a strong ETag naming the dataset before it
    downloads one.
    """
    data = gtfs_zip() if body is None else body
    headers = {"ETag": etag} if etag else None

    async def respond(method: str, request_url: URL, _: Any) -> StreamedResponse:
        return StreamedResponse(method, request_url, data, headers)

    aioclient_mock.head(url, headers=headers)
    aioclient_mock.get(url, side_effect=respond)


async def start_discovery(hass: HomeAssistant, **data: Any) -> ConfigFlowResult:
    """Start the discovery flow the feeds step starts for mdb-1."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_FEED_ID: "mdb-1",
            CONF_TITLE: "Example Transit – Buses",
            CONF_NEEDS_API_KEY: False,
            CONF_API_KEY_URL: None,
            **data,
        },
    )


def set_zone(
    hass: HomeAssistant, entity_id: str, place: tuple[float, float], radius: float
) -> None:
    """Set a zone's state at a place, with a radius in meters."""
    hass.states.async_set(
        entity_id,
        "0",
        {
            EntityStateAttribute.LATITUDE: place[0],
            EntityStateAttribute.LONGITUDE: place[1],
            ZoneEntityStateAttribute.RADIUS: radius,
        },
    )


async def add_subentry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subentry_type: str,
    data: dict[str, Any],
    *,
    subentry_id: str,
    title: str,
    unique_id: str,
) -> None:
    """Add a subentry to a loaded entry and wait for the entry to reload."""
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(data),
            subentry_id=subentry_id,
            subentry_type=subentry_type,
            title=title,
            unique_id=unique_id,
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
