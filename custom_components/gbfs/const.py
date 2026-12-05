"""Constants for the GBFS integration."""

from datetime import timedelta

DOMAIN = "gbfs"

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
