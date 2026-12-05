"""Constants for the GBFS integration."""

from datetime import timedelta

DOMAIN = "gbfs"

CONF_STATION_ID = "station_id"

SUBENTRY_TYPE_STATION = "station"

# The files a system lists its rentable vehicles in (GBFS 3.x, then 2.x).
VEHICLE_FILES = frozenset({"vehicle_status", "free_bike_status"})

UPDATE_INTERVAL = timedelta(seconds=60)
