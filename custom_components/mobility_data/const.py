"""Constants for the MobilityData (GTFS & GBFS) integration."""

from enum import StrEnum

DOMAIN = "mobility_data"

CONF_FEED_TYPE = "feed_type"
# The feed picked from the search.
CONF_FEED = "feed"


class FeedType(StrEnum):
    """The kind of feed a config entry follows."""

    GBFS = "gbfs"
    GTFS = "gtfs"


# The radius the search circle starts with, in meters.
DEFAULT_SEARCH_RADIUS = 5000
