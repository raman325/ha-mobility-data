# MobilityData (GTFS & GBFS) for Home Assistant

Shows how many shared bikes, e-bikes, scooters and other vehicles are
available at docking stations and in areas you choose, for any system that
publishes a [GBFS](https://gbfs.org) feed.

For transit feeds (GTFS), it shows the next departures from the stations
and trips you choose, or from the stations nearest a person wherever they
are, with realtime predictions, service alerts and vehicle positions where
the feed publishes them, and when on-demand service (GTFS-Flex) is
available where you are.

## Install

Until the integration is listed in the Home Assistant Marketplace, add this
repository as a custom repository in HACS (category: Integration), install
**MobilityData (GTFS & GBFS)**, and restart Home Assistant. Home Assistant
2026.12 or newer is required.

## Add a feed

Go to **Settings > Devices & services > Add integration > MobilityData (GTFS &
GBFS)** and choose one of:

- **Find feeds near a location.** Draw a circle on the map (it starts at
  your home with a 5 km radius). The
  [Mobility Database](https://mobilitydatabase.org) catalog gives each
  system's coverage as a bounding box (a latitude and longitude rectangle),
  and the integration lists the systems whose box reaches into your circle,
  nearest first: those covering the circle's center, then the others by
  how far their box is from it.
  Systems that need credentials, ones the catalog marks as replaced by
  another entry, and ones you already added, aren't listed; when one
  provider runs several systems nearby, each is shown with its catalog ID.
  A system the catalog gives no bounding box for can't be found this way;
  add it by its URL instead. Each system you pick is checked and then
  offered under **Discovered** on the integrations page, where you add it.
  The closing message names any pick that wasn't offered and why: it can't
  be read, it's already added, it's already waiting under Discovered, or
  you picked the same system twice. A system you once ignored is offered
  again when you pick it, and stays ignored unless you add it.
- **Enter a bike or scooter share's GBFS URL**: the system's auto-discovery
  URL, usually ending in `gbfs.json`. A pending offer doesn't stop you from
  adding a system this way.
- **Enter a transit feed's GTFS URLs**: the schedule (a zip file) and,
  optionally, its GTFS Realtime trip updates, vehicle positions and service
  alerts. Use this for a feed that isn't in the catalog. A user name and
  password in a URL (`https://user:password@host/…`) are sent, as HTTP
  Basic authentication, with the requests for that URL, and through a
  redirect only while it stays at the URL's address (scheme, host and
  port). They are kept out of the entry's ID and title. Realtime feeds
  that need an API key can't be added this way. While the feed is added,
  the schedule is downloaded and each realtime URL is fetched once. If a
  URL refuses the user name and password in it, nothing is added: you're
  taken back to the form with that field marked. The check stops at the
  first realtime URL refusing them, so when several would, only that one is
  marked (in every field you gave it). A realtime URL refusing a request
  that didn't carry your user name and password, or failing otherwise,
  doesn't stop the feed: it is skipped until it works, and a refusal is
  logged as a warning.

A system can be added if it lists docking stations or free-floating
vehicles. A seasonal system with no stations right now is fine. A system
that refuses access (HTTP 401 or 403) can be added only if it takes a user
name and password (HTTP Basic authentication): add it by its URL with them
in it, as `https://user:password@host/…`. They are sent to each of the
system's files at that URL's address (scheme, host and port), through a
redirect too while it stays there, and never to another address: a system
whose files elsewhere refuse access can't be added. A file the system
lists with a user name and password of its own gets those instead. The
URL's credentials are kept out of the entry's ID and title.

The search lists transit feeds too, under **Transit schedules (GTFS)**.
Feeds the catalog gives a status other than active (inactive, deprecated,
development or future), feeds it marks as replaced by another entry, feeds
it keeps no copy of the latest schedule for, or one at a URL that can't be
fetched (a catalog feed's schedule is downloaded from that copy, not from
the producer), and ones you already
added aren't listed; a feed with no status is listed. A
feed whose bounding box is more than 200 km corner to corner is marked
"(large region)". Transit picks are offered under **Discovered** without a
check. When you add one whose realtime feeds need an API key, you're asked
for it, with a link to the producer's instructions or, when the catalog
has none, to the feed's catalog page. The key is checked with the producer
before the feed is added; if the producer refuses it, you're asked again.
Adding a transit feed downloads and indexes its whole schedule, which for a
large region can take a few minutes; the dialog shows the progress. If it
fails, the dialog says why and nothing is added.

## Change a system's URL

If a system moves its feed, open the system's entry and choose
**Reconfigure**, then enter the new auto-discovery URL. The URL must serve
the same system (the same GBFS `system_id`); a URL of a different system is
refused, so add that one as a new system instead. The stations and areas
you added are kept, and the system reloads with the new URL.

If the URL starts serving a different system, the entry fails to set up
and says so. Reconfigure it with the URL its system moved to, or remove it.

Transit feeds can't be reconfigured: remove the feed and add it again.

## Stations

On the system's page, **Add station** lists its stations, closest to your
home first. Each station gets sensors for vehicles available, docks
available (not for virtual stations), and one count per vehicle group the
system has: classic bikes, e-bikes, cargo bikes, scooters, mopeds, cars and
other vehicles.

If the system has no stations right now, the station picker aborts.

## Areas

If the system publishes vehicles, **Add area** counts the free-floating
vehicles inside a circle. Choose one of:

- A zone. The area follows the zone's position and size.
- A person or device tracker, and a radius. The area moves with it.
- A spot on the map and a radius.

Each area gets these sensors:

- Vehicles available.
- One count per vehicle group the system has.
- Nearest vehicle: the distance from the circle's center to the closest
  counted vehicle. Unknown when no vehicle is inside.

To change an area, use **Change area**. A map area can be moved or renamed;
a zone area can be pointed at another zone. If the zone is deleted or its
entity ID is renamed, the area's sensors are unavailable until a zone with
that entity ID exists again or you pick another zone.

A tracker area can follow another person or device tracker, or get a new
radius. A tracker that reports only the zone it's in, such as a router-based
tracker or a person it is the source of, is placed at that zone's center and
follows the zone when it moves; an older scanner that reports only being
home is placed at home. If the tracker reports neither coordinates (finite
numbers) nor a zone (a person away without GPS), is unknown or unavailable,
or is deleted, the area's sensors are unavailable until it can be placed
again. If the tracker's entity ID is renamed, the area's sensors are
unavailable until a tracker with that entity ID exists again or you pick
another tracker. Positions never leave Home Assistant: the system's vehicle
list is downloaded whole and filtered locally.

A tracker area's title includes its radius, such as "Alex (500 m)". Its
entity IDs keep the radius from when the area was added, because Home
Assistant doesn't rename entity IDs when the title changes.

### What is counted

- Only vehicles reported as not reserved and not disabled, and not past
  the time the feed says they're available until. A vehicle whose status
  the feed leaves out, or whose end of availability can't be read, isn't
  counted. Counts are taken at each poll, so a vehicle whose availability
  ends between two polls is counted until the next one.
- Vehicles parked at a station aren't counted in areas. The station's
  sensors count them.
- There are no per-vehicle entities: GBFS rotates vehicle IDs after each
  trip.

## Stops

On a transit feed's page, **Add stop** shows the next departures from a
station. Find the station in a zone or in a circle on the map (it starts at
your home with a 1 km radius), then pick it. A station with several
platforms is one choice, and its board shows every platform, also those
outside the circle. You can then narrow the board to some routes, and to
some headsigns (where the vehicle is going, as shown at the station);
leave either empty for all. **Change routes and headsigns** narrows it
differently later. The routes and headsigns it has stay on offer and
picked, also those the station no longer has. A headsign is unpicked only
when the station shows it just on routes you leave out, while every route
you keep serves the station. With no headsign ticked, the board shows all
of them, also when a route change leaves none ticked; with nothing to
change, it says so.

Each stop gets these entities:

- Next departure, second departure and third departure (the last two are
  disabled at first): when it leaves. That is the predicted departure when
  realtime predicts one, else the later of the scheduled departure and the
  predicted arrival (a vehicle arriving late can't leave on time).
  Attributes: `route_id`, `route_name`, `headsign` (the one shown where
  you board, which can differ from the run's), `scheduled_departure`,
  `predicted_departure`, `delay_seconds`, `realtime`, `canceled` (a run
  realtime cancelled stays on the board, at its scheduled time), `trip_id`,
  `service_date` (the schedule's day the run belongs to: past midnight, a
  run often belongs to the day before; unknown for a run realtime adds
  without a day) and `alerts` (the headers of the alerts in effect when it
  leaves). When realtime places the vehicle:
  `vehicle_latitude`, `vehicle_longitude`, `occupancy_status` and
  `current_status`. Unknown when there are fewer departures.
- Service alerts, when the feed publishes service alerts: how many alerts
  in effect now apply to the board, with what each says (`header`,
  `effect`, `severity`, `url`) in the `alerts` attribute. An alert applies
  when what it names together (a route, a direction, a stop) meets in a
  departure the board shows, scheduled or added by realtime; when it names
  only the station or one of its platforms, or only the agency; or when it
  names a run on the board.
- Next vehicle, a device tracker, when the feed publishes vehicle
  positions: the vehicle of the first departure realtime places, with its
  route, headsign, trip and occupancy. Unavailable while no departure has
  one.

The board looks ahead as far as it takes to find three departures: over
night, over a weekend or past a holiday.

## Trips

**Add trip** shows the next departures from one station to another. Find
and pick the origin station, then the destination station, each in a zone
or on the map; the origin isn't offered as the destination, and each end
gets every platform of its station. Only runs you can board at the origin
and leave at the destination are shown; between stations with several
platforms, a boarding reaching several destination platforms is one
departure, at its earliest arrival.

Each trip gets the same entities as a stop. Its departure sensors also have
`scheduled_arrival` and `predicted_arrival` at the destination, and
`is_first` and `is_last` (whether it is the first or last scheduled
departure of its service day between the two stations). Its service alerts
are those of a board of both stations narrowed to the routes serving both,
and those on its departures; when no route serves both, only those on its
departures. A trip can't be changed; remove it and add another.

## On-demand service

**Add on-demand service** shows when on-demand service (GTFS-Flex: dial-a-
ride, or a route that leaves its path on request) picks up in a circle;
service that only drops off there isn't shown. Choose a zone, a person or
device tracker and a radius, or a spot on the map, a radius and a name, as
for an area; you can then narrow it to some of the routes picking up
there. A tracker is accepted even when no service is near it now, since it
may move where service is. **Change routes** narrows it differently later.
It offers the routes picking up there now and the ones already picked, so
a tracker away from service or without a position, or a zone that moved or
was deleted, keeps its choice; with no routes picked, it can't be used
while the zone or tracker can't be placed.

Each one gets:

- Next window, a timestamp: when service next picks up, or started while
  it is picking up. Attributes: `window_end`, `route_id`, `route_name`,
  `pickup_type` (`regular`, `phone_agency` or `coordinate_with_driver`;
  empty when the schedule's value can't be read, which counts as picking
  up) and `drop_off_type` (the same, or `none` when it doesn't drop off
  there), and, for each of pickup and drop-off that must be booked:
  `*_booking_earliest`, `*_booking_latest`, `*_phone_number`,
  `*_booking_url`, `*_info_url` and `*_message`. The message is the
  booking rule's pickup or drop-off message when only that side must be
  booked, and its general message when both must be (or the side has
  none).
- Available now, a binary sensor: on while service is picking up.

They follow the zone or tracker as an area does, and are unavailable while
it can't be placed.

## Nearby departures

**Add nearby departures** shows the next departures from the stations
nearest a person or device tracker, wherever it goes. Pick the tracker, a
radius (500 m at first) and how many stations to keep (5 at first, up to
20). The board keeps the stations with a stop within the radius, nearest
first by the distance to their closest stop in it (stations as far away
go by station ID), and shows every platform of each, also those outside
the circle, as a stop does. A tracker without a position now is accepted:
it may get one later. **Change tracker, radius or stations** changes any of
the three. A board's title includes its radius, such as "Alex nearby
(500 m)"; two boards can follow one tracker with different radii or
station counts.

Each board gets these entities:

- Next departure, second departure and third departure (the last two are
  disabled at first): the soonest departures from all its stations
  together, with the same state and attributes as a stop's, plus
  `station_name`, `station_id` and `distance_m` (how far the departure's
  station is from the tracker, in whole meters).
- Nearest station: the nearest station's name. Attributes: `station_id`
  and `distance_m`.
- Service alerts, when the feed publishes service alerts: as on a stop
  showing every route, for the board's stations.

The board follows the tracker as an area does (a tracker reporting only the
zone it's in is placed at that zone's center). When it moves, the distances
update at once. Its departures and service alerts are read with every
regular poll (see [Data](#data)), and between polls only when it keeps
other stations than before. Until that read lands, departures of a station
it no longer keeps aren't shown, and service alerts are unknown. Losing the
tracker's position, or moving out of range of every station, reads nothing:
the departures are hidden at once. While the tracker can't be placed, every
entity of the board is unavailable. With stations in range but no
departures, the departure sensors are unknown and the nearest station still
shows; with no station in range, all its entities are unknown. A nearby
board has no route or headsign filter and no next vehicle tracker.
Positions never leave Home Assistant: the schedule and realtime feeds are
downloaded whole.

## Alerts

A transit feed that publishes service alerts gets an **Active alerts**
sensor on the feed's own device: how many alerts are in effect now. Its
`alerts` attribute lists each one in full (`id`, `header`, `description`,
`cause`, `effect`, `severity`, `url` and `active_periods`). The `alerts`
attributes aren't recorded in history, because a large agency's alerts
can exceed what the recorder keeps.

## Data

The integration polls every minute. Each GBFS file is re-read only once its
`ttl` (counted from the file's `last_updated`) or its HTTP freshness
lifetime lapses, whichever is shorter, so a file that updates less often
than every minute is fetched less often. Vehicles are fetched only while
the system has an area. If the vehicles can't be fetched, only the area
sensors become unavailable.

Transit departures are read every minute when the feed has realtime, else
every 5 minutes, and again just after a board's first departure leaves or
on-demand service starts or stops picking up, so the sensors move on at
once. They are also read when on-demand service's zone or tracker moves,
or a nearby board's tracker moves to other stations: right away, or, when
departures were read for a move less than 10 seconds before or are being
read at the time, 10 seconds after that read. If a realtime feed can't be
read, departures show the schedule until it can, and the log says once
when it stops working and once when it's back. If a catalog feed's realtime
refuses its API key, or wants one the feed was added without, Home
Assistant asks for a key. A realtime feed refusing requests a key can't
fix (one added by its URL, one the catalog lists without saying how it
takes a key, or one the key never reaches because it sends the request on
to another server) raises a repair issue instead; departures show the
schedule meanwhile, or are unavailable while a realtime URL refuses the
user name and password in it, and the issue goes once the feed answers
again.

When a new schedule no longer has a stop's or trip's stations, its entities
become unavailable and a repair issue names it; it clears if the stations
come back.

Transit schedules are kept in `.cache/mobility_data` in your configuration
directory, which backups leave out. Each is checked for a new version once
a day and rebuilt only when it changed; removing the feed deletes it. If a
schedule can't be downloaded, the catalog can't be read, or the daily check
fails, the integration tries again in 15 minutes. When trying again soon
can't help (the catalog no longer lists the feed or a copy of its schedule,
it now lists the feed's ID as another kind of feed, such as a bike or
scooter system, it lists a schedule address the integration won't fetch,
the schedule's download is refused, or the schedule can't be read until
the producer publishes a new one), a repair issue says why,
and the feed is tried once a day instead. A feed already open keeps its schedule meanwhile. The issue
goes once the schedule opens or updates again.

## Credits

The icon and logo are derived from MobilityData's logo in
[MobilityData/gtfs-validator](https://github.com/MobilityData/gtfs-validator),
under the Apache License 2.0. See
[BRAND-LICENSE.txt](custom_components/mobility_data/BRAND-LICENSE.txt) for
the source, the changes made and the license text. This integration isn't affiliated with or endorsed by
MobilityData; it uses their public catalog, the
[Mobility Database](https://mobilitydatabase.org).
