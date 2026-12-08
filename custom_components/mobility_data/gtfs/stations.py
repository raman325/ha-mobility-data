"""Stations of a GTFS feed, whole: every boarding stop of each."""

from collections.abc import Iterable

from aiomobilitydatabase.feeds import StationGroup, TransitFeedHandle
from aiomobilitydatabase.feeds.transit import group_stations


def whole_stations(
    handle: TransitFeedHandle, stations: Iterable[StationGroup]
) -> dict[str, StationGroup]:
    """Return each station with all its boarding stops, by id, in the given order.

    The library's pickers group only the stops inside a circle. These are
    grouped by the library's own rule over the schedule's stops of these
    stations only: a station's id is its stops' parent, or a lone stop's.
    So a station is the same set of platforms wherever it was found from.
    """
    ids = [station.id for station in stations]
    wanted = set(ids)
    members = [
        stop
        for stop in handle.stops
        if stop.id in wanted or stop.parent_station in wanted
    ]
    whole = {
        station.id: station for station in group_stations(members, handle.stops_by_id)
    }
    return {station_id: whole[station_id] for station_id in ids}
