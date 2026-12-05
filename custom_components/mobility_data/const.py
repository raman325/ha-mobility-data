"""Constants for the MobilityData (GTFS & GBFS) integration."""

from datetime import timedelta
from enum import StrEnum

DOMAIN = "mobility_data"

CONF_STATION_ID = "station_id"

SUBENTRY_TYPE_STATION = "station"
SUBENTRY_TYPE_AREA = "area"

# The radius a new map-picked area starts with, in meters.
DEFAULT_AREA_RADIUS = 500

# The file a system lists its docking stations in.
STATION_FILE = "station_information"
# The files a system lists its rentable vehicles in (GBFS 3.x, then 2.x).
VEHICLE_FILES = frozenset({"vehicle_status", "free_bike_status"})

UPDATE_INTERVAL = timedelta(seconds=60)

CONF_FEED_TYPE = "feed_type"
CONF_GBFS_FEEDS = "gbfs_feeds"
# Discovery data: the system the feeds step checked, and its title.
CONF_SYSTEM_ID = "system_id"
CONF_TITLE = "title"


class FeedType(StrEnum):
    """The kind of feed a config entry follows."""

    GBFS = "gbfs"
    GTFS = "gtfs"


# The radius the search circle starts with, in meters.
DEFAULT_SEARCH_RADIUS = 5000
