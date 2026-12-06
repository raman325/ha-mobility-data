"""Constants of GBFS systems."""

from datetime import timedelta

CONF_STATION_ID = "station_id"
# Discovery data: the system the feeds step checked.
CONF_SYSTEM_ID = "system_id"

SUBENTRY_TYPE_STATION = "station"
SUBENTRY_TYPE_AREA = "area"

# The radius a new map-picked or tracker area starts with, in meters.
DEFAULT_AREA_RADIUS = 500

# The file a system lists its docking stations in.
STATION_FILE = "station_information"
# The files a system lists its rentable vehicles in (GBFS 3.x, then 2.x).
VEHICLE_FILES = frozenset({"vehicle_status", "free_bike_status"})

UPDATE_INTERVAL = timedelta(seconds=60)
