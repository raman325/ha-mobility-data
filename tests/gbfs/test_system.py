"""Tests for reading and naming a GBFS system."""

from aiomobilitydatabase.feeds import GbfsSystemInfo
import pytest

from custom_components.mobility_data.gbfs.system import system_title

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
