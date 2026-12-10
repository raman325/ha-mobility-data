"""Constants of GTFS feeds."""

from datetime import timedelta

# Entry data of a feed from the catalog.
CONF_FEED_ID = "feed_id"
# Entry data of a feed added by its URLs.
CONF_STATIC_URL = "static_url"
CONF_TRIP_UPDATES_URL = "trip_updates_url"
CONF_VEHICLE_POSITIONS_URL = "vehicle_positions_url"
CONF_SERVICE_ALERTS_URL = "service_alerts_url"
CONF_STATIC_FEED_ID = "static_feed_id"

# How often the schedule is checked for a new dataset.
STATIC_UPDATE_INTERVAL = timedelta(hours=24)
# How soon a schedule that couldn't be opened is tried again.
STATIC_RETRY_INTERVAL = timedelta(minutes=15)
# Realtime calls this soon after a download share it.
RT_MIN_INTERVAL = timedelta(seconds=30)
# How often departures are read, with and without a realtime source.
REALTIME_INTERVAL = timedelta(seconds=60)
SCHEDULE_INTERVAL = timedelta(minutes=5)
# How many departures a board shows, and how many windows of on-demand
# service are read.
DEPARTURES = 3
WINDOWS = 3

SUBENTRY_TYPE_STOP = "stop"
SUBENTRY_TYPE_TRIP = "trip"
SUBENTRY_TYPE_ON_DEMAND = "on_demand"
SUBENTRY_TYPE_NEARBY = "nearby"

# Subentry data of a stop board: the station's stops, and the routes and
# headsigns it shows (none: all). On-demand service stores its circle and
# routes.
CONF_STOP_IDS = "stop_ids"
CONF_ROUTE_IDS = "route_ids"
CONF_HEADSIGNS = "headsigns"
# Subentry data of a trip: the stops and names of both stations.
CONF_ORIGIN_STOP_IDS = "origin_stop_ids"
CONF_ORIGIN_NAME = "origin_name"
CONF_DESTINATION_STOP_IDS = "destination_stop_ids"
CONF_DESTINATION_NAME = "destination_name"
# The station picked in a subentry flow.
CONF_STATION_ID = "station_id"

# Subentry data of a nearby board: beside its tracker and radius, how many of
# the stations nearest the tracker it keeps.
CONF_MAX_STATIONS = "max_stations"

# The radius a new map circle starts with, in meters.
DEFAULT_RADIUS = 1000
# The radius a new nearby board starts with, in meters, and how many stations
# it keeps; it keeps at most MAX_STATIONS.
DEFAULT_NEARBY_RADIUS = 500
DEFAULT_MAX_STATIONS = 5
MAX_STATIONS = 20

# How many stations the stop and trip pickers list: the nearest to the zone
# or spot picked. They search FIRST_SEARCH_RADIUS (meters) first, then a
# circle beyond half the earth's circumference, which holds every point.
NEAREST_STATIONS = 25
FIRST_SEARCH_RADIUS = 50_000
WHOLE_EARTH_RADIUS = 20_038_000
