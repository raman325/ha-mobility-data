"""Constants of GBFS systems."""

from datetime import timedelta

CONF_STATION_ID = "station_id"

# Whether an area's vehicles are shown on the map.
CONF_SHOW_ON_MAP = "show_on_map"

SUBENTRY_TYPE_STATION = "station"
SUBENTRY_TYPE_AREA = "area"

# The radius a new map-picked or tracker area starts with, in meters.
DEFAULT_AREA_RADIUS = 500

# The file a system lists its docking stations in.
STATION_FILE = "station_information"
# The files a system lists its rentable vehicles in (GBFS 3.x, then 2.x).
VEHICLE_FILES = frozenset({"vehicle_status", "free_bike_status"})

UPDATE_INTERVAL = timedelta(seconds=60)

# The translation keys of an area's closest, second and third closest vehicle
# trackers, by slot.
CLOSEST_VEHICLE_KEYS = (
    "closest_vehicle",
    "second_closest_vehicle",
    "third_closest_vehicle",
)
