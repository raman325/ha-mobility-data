"""Constants for the MobilityData (GTFS & GBFS) integration."""

from enum import StrEnum

DOMAIN = "mobility_data"

CONF_FEED_TYPE = "feed_type"
CONF_GBFS_FEEDS = "gbfs_feeds"
CONF_GTFS_FEEDS = "gtfs_feeds"
# Discovery data: the title of the feed the feeds step picked.
CONF_TITLE = "title"


class FeedType(StrEnum):
    """The kind of feed a config entry follows."""

    GBFS = "gbfs"
    GTFS = "gtfs"


# The radius the search circle starts with, in meters.
DEFAULT_SEARCH_RADIUS = 5000
