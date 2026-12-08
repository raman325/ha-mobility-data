"""Tests for reading and naming a GBFS system."""

from aiomobilitydatabase.feeds import GbfsSystemInfo
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant

from custom_components.mobility_data.gbfs.system import async_read_system, system_title

from . import V3_URL, mock_feed

UNNAMED = GbfsSystemInfo(
    system_id="unnamed",
    name=None,
    short_name=None,
    operator=None,
    timezone=None,
    languages=(),
    url=None,
    purchase_url=None,
    start_date=None,
    phone_number=None,
    email=None,
    feed_contact_email=None,
    license_url=None,
    terms_url=None,
    privacy_url=None,
    opening_hours=None,
)


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("https://user:secret@gbfs.example.com/gbfs.json", "gbfs.example.com"),
        # No host to name it by: the URL, without its credentials.
        ("foo://user:secret@/gbfs.json", "foo:///gbfs.json"),
    ],
)
def test_title_of_an_unnamed_system(url: str, title: str) -> None:
    """Test an unnamed system is titled without the credentials in its URL."""
    assert system_title(UNNAMED, url) == title


async def test_catalog_url_credentials_are_not_sent_to_listed_files(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test credentials in a URL the user didn't enter aren't sent as theirs.

    The library alone handles them: it sends them to gbfs.json only.
    """
    mock_feed(aioclient_mock, "v3")
    system = await async_read_system(
        hass, V3_URL.replace("https://", "https://u:p@"), entered=False
    )
    assert system.system_id == "example_bikes"
    sent = {url.path: headers for _, url, _, headers in aioclient_mock.mock_calls}
    assert "Authorization" not in (sent["/v3/system_information.json"] or {})
