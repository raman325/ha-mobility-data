# Details

The fine print behind the [README](../README.md). The sections follow the
README's.

## Add a feed

### Find feeds near a location

- The circle starts at your home with a 5 km radius.
- The [Mobility Database](https://mobilitydatabase.org) catalog gives each
  system's coverage as a bounding box (a latitude and longitude rectangle).
  The integration lists the systems whose box reaches into your circle,
  nearest first: those covering the circle's center, then the others by how
  far their box is from it.
- Systems that need credentials, ones the catalog marks as replaced by
  another entry, and ones you already added, aren't listed.
- When one provider runs several systems nearby, each is shown with its
  catalog ID.
- A system the catalog gives no bounding box for can't be found this way;
  add it by its URL instead.
- The system you pick is read before it's added. If it can't be read, the
  list stays open and says why, so you can pick another.
- A system you once ignored is listed, and picking it adds it.

#### Transit feeds in the search

The search lists transit feeds too, after the bike and scooter share
systems.

- These aren't listed:
  - feeds the catalog gives a status other than active (inactive,
    deprecated, development or future);
  - feeds it marks as replaced by another entry;
  - feeds it keeps no copy of the latest schedule for, or one at a URL that
    can't be fetched (a catalog feed's schedule is downloaded from that
    copy, not from the producer);
  - ones you already added.
- A feed with no status is listed, as is one you once ignored; picking
  that one adds it.
- A feed whose bounding box is more than 200 km corner to corner is marked
  "(large region)".
- When you add one whose realtime feeds need an API key, you're asked for
  it, with a link to the producer's instructions or, when the catalog has
  none, to the feed's catalog page. The key is checked with the producer
  before the feed is added; if the producer refuses it, you're asked again.

### Enter a GBFS URL

- Enter the system's auto-discovery URL, usually ending in `gbfs.json`.

### Which GBFS systems can be added

- A system can be added if it lists docking stations or free-floating
  vehicles. A seasonal system with no stations right now is fine.
- A system that refuses access (HTTP 401 or 403) can be added only if it
  takes a user name and password (HTTP Basic authentication): add it by its
  URL with them in it, as `https://user:password@host/…`.
- They are sent to each of the system's files at that URL's address
  (scheme, host and port), through a redirect too while it stays there, and
  never to another address: a system whose files elsewhere refuse access
  can't be added.
- A file the system lists with a user name and password of its own gets
  those instead.
- The URL's credentials are kept out of the entry's ID and title.

### Enter GTFS URLs

- Enter the schedule (a zip file) and, optionally, its GTFS Realtime trip
  updates, vehicle positions and service alerts. Use this for a feed that
  isn't in the catalog.
- Realtime feeds that need an API key can't be added this way.
- A user name and password in a URL (`https://user:password@host/…`) are
  sent, as HTTP Basic authentication, with the requests for that URL, and
  through a redirect only while it stays at the URL's address (scheme, host
  and port). They are kept out of the entry's ID and title.
- While the feed is added, the schedule is downloaded and each realtime URL
  is fetched once.
- If a URL refuses the user name and password in it, nothing is added:
  you're taken back to the form with that field marked. The check stops at
  the first realtime URL refusing them, so when several would, only that
  one is marked (in every field you gave it).
- A realtime URL refusing a request that didn't carry your user name and
  password, or failing otherwise, doesn't stop the feed: it is skipped
  until it works, and a refusal is logged as a warning.

### Adding a transit feed

Adding a transit feed downloads and indexes its whole schedule, which for a
large region can take a few minutes; the dialog shows the progress. If it
fails, the dialog says why and nothing is added.

### Change a system's URL

- If a system moves its feed, open the system's entry and choose
  **Reconfigure**, then enter the new auto-discovery URL.
- The URL must serve the same system (the same GBFS `system_id`); a URL of
  a different system is refused, so add that one as a new system instead.
- The stations and areas you added are kept, and the system reloads with
  the new URL.
- If the URL starts serving a different system, the entry fails to set up
  and says so. Reconfigure it with the URL its system moved to, or remove
  it.
- Transit feeds can't be reconfigured: remove the feed and add it again.

## Bike and scooter share (GBFS)

### Stations

- On the system's page, **Add bike & scooter station** lists its stations,
  closest to your home first. Each shows:
  - its street, when the system publishes an address: the part before the
    first comma. If that part is the station's published post code, it is
    dropped and the next part is the street; if it has no letters, it is
    taken as a house number and joined to the next part, so
    `12, rue de Rivoli, 75001 Paris` shows `12 rue de Rivoli`. The street
    is left out when it has no letters, or when it (with or without the
    house number) repeats the station's name or one of its comma-separated
    parts, since the name already says where the station is;
  - its distance from your home and one of eight compass directions (none
    when the distance rounds to 0.0, as at your home).
- The added station is called by its name and address, e.g.
  `DDOT Pin 158 · 1400 K St NW`, or just its name without a usable
  address. The name is set when the station is added; rename it as you
  like.
- Each station gets sensors for vehicles available, docks available (not
  for virtual stations), and one count per vehicle group the system has:
  classic bikes, e-bikes, cargo bikes, scooters, mopeds, cars and other
  vehicles.
- A station's sensors are unavailable while the station is missing from
  the feed, or the feed doesn't report it as installed.
- If the system has no stations right now, the station picker aborts.

### Areas

#### Changing an area

- To change an area, use **Change area**.
- A map area can be moved or renamed.
- A tracker area can follow another person, device tracker or zone, or get
  a new radius.
- Any area can be set to show or hide its vehicles on the map, in the last
  step (see [Vehicles on the map](#vehicles-on-the-map)).

#### Following a tracker

- An area can follow a zone as it follows a tracker: it is centered on the
  zone and moves when the zone is moved. Its size is the radius picked, not
  the zone's; resizing the zone changes nothing. A zone without a position
  can't be picked. Unlike on-demand service and nearby boards, an area
  takes a zone with nothing inside: vehicles move.
- A tracker that reports only the zone it's in, such as a router-based
  tracker or a person it is the source of, is placed at that zone's center
  and follows the zone when it moves.
- An older scanner that reports only being home is placed at home.
- If the tracker reports neither coordinates (finite numbers) nor a zone (a
  person away without GPS), is unknown or unavailable, or is deleted, the
  area's sensors and trackers are unavailable until it can be placed again.
- If the tracker's or zone's entity ID is renamed, or the zone is deleted,
  the area's sensors and trackers are unavailable until one with that
  entity ID exists again or you pick another.
- The closest-vehicle trackers can't be picked: an area following one could
  end up placed by its own vehicles (or by another area's, in turn placed by
  it) and stay unavailable.
- For how the tracker's position stays in Home Assistant, see
  [Positions](#positions).
- A tracker area's title includes its radius, such as "Alex (500 m)". Its
  entity IDs keep the radius from when the area was added, because Home
  Assistant doesn't rename entity IDs when the title changes.

#### What is counted

- Only vehicles reported as not reserved and not disabled, and not past the
  time the feed says they're available until. A vehicle whose status the
  feed leaves out, or whose end of availability can't be read, isn't
  counted. Counts are taken at each poll, so a vehicle whose availability
  ends between two polls is counted until the next one.
- Vehicles parked at a station aren't counted in areas. The station's
  sensors count them.
- There are no lasting per-vehicle entities: GBFS systems give a vehicle a
  new ID after each trip. The closest-vehicle trackers follow ranks (see
  [Closest vehicles](#closest-vehicles)), and an area can show each vehicle
  on the map for as long as it's free (see
  [Vehicles on the map](#vehicles-on-the-map)).

#### Closest vehicles

Each area has three device trackers: its closest, 2nd closest and 3rd
closest vehicle, out of the vehicles the area counts. Only the closest is
enabled at first; enable the others from the area's device.

- A tracker follows a rank, not a vehicle. When the closest vehicle is
  rented, the next one moves up.
- The tracker's state is the zone the vehicle is in, or away, as for any
  device tracker.
- Its attributes: `distance`, from the area's center, is always shown. The
  others are left out when the system doesn't publish them:
  - `vehicle_type`: the type's name, as the system publishes it. Also left
    out when the name is blank.
  - `vehicle_group`: the kind of vehicle: `classic_bike`, `e_bike`,
    `cargo_bike`, `scooter`, `moped`, `car` or `other_vehicle` (shown
    translated, as "E-bike" and so on). Also left out when the vehicle's
    type, or its kind, is unknown.
  - `current_range`: how far the vehicle can go on its charge or fuel.
  - `current_fuel_percent`: the charge or fuel left, on GBFS's scale of 0
    to 1, as published: 0.65 means 65%.
  - `rental_uris`: links to rent the vehicle in the operator's apps or
    website. They aren't recorded.
- `distance` and `current_range` carry no unit: they are in meters, or in
  feet when Home Assistant uses US customary units.
- A tracker with no vehicle at its rank is unavailable. All three are
  unavailable while a poll fails, or only its vehicle fetch does.
- The closest tracker's `distance` is the same distance as the "Nearest
  vehicle" sensor. In meters they hold the same value (the sensor's card
  shows it to the meter); in feet they can differ by up to about 0.2 ft,
  because the sensor converts its rounded meters while the tracker rounds
  after converting. If you change the sensor's unit, the tracker doesn't
  follow it.

#### Vehicles on the map

- Only the vehicles the area's sensors count appear: rentable free-floating
  vehicles inside an area set to show them.
- A vehicle inside several such areas of a system appears once. Its state is
  its distance from the nearest of their centers, in meters, or in feet when
  Home Assistant uses US customary units.
- An event is named after the vehicle's type: the name the system publishes,
  else the kind of vehicle ("E-bike", "Scooter"), else "Vehicle".
- While a poll fails, or only its vehicle fetch does, no vehicles are shown:
  their positions can't be trusted. They're back at the next poll that
  works.
- Events aren't in the entity registry, and their entity IDs aren't stable:
  a map card finds them by their source, not by ID.
- To change only the checkbox, change the area and submit its place as it
  is: the map step comes after it.
- The positions aren't recorded. The events are, unless you exclude them
  with `recorder: exclude: domains: [geo_location]`. That leaves out every
  `geo_location` source: the recorder can't filter by source, and the
  events' entity IDs are named after vehicle types, not after this
  integration.
- The checkbox controls only the map events. The closest-vehicle trackers
  are ordinary device trackers: the Map panel, or a map card with
  `show_all`, shows the enabled ones whatever the checkbox, and their
  positions are recorded like any tracker's.

## Transit (GTFS)

### Stops

#### Picking the station

- The station is picked from up to 25 stations nearest a zone (Home by
  default) or a spot on the map, nearest first, with distance and
  direction. The map starts at your home.
- A zone counts from its center, however large it is. A zone without a
  position can't be picked.
- Distance is in your unit system, to the station's nearest platform; the
  direction is the compass point from the zone or spot to that platform,
  left out when the distance shows as 0.0.
- However far the nearest stations are, they are listed. A feed with no
  station with a position can't add a board.
- A station with several platforms is one choice, and its board shows every
  platform.
- You can then narrow the board to some routes, and to some headsigns
  (where the vehicle is going, as shown at the station); leave either empty
  for all.

#### Changing routes and headsigns

- **Change routes and headsigns** narrows the board differently later.
- The routes and headsigns it has stay on offer and picked, also those the
  station no longer has.
- A headsign is unpicked only when the station shows it just on routes you
  leave out, while every route you keep serves the station.
- With no headsign ticked, the board shows all of them, also when a route
  change leaves none ticked.
- With nothing to change, it says so.

#### Departure sensors

Next departure, second departure and third departure (the last two are
disabled at first) show when it leaves. That is the predicted departure
when realtime predicts one, else the later of the scheduled departure and
the predicted arrival (a vehicle arriving late can't leave on time). They
are unknown when there are fewer departures.

Attributes:

- `route_id`, `route_name`, `scheduled_departure`, `predicted_departure`,
  `delay_seconds`, `realtime` and `trip_id`.
- `headsign`: the one shown where you board, which can differ from the
  run's.
- `canceled`: a run realtime cancelled stays on the board, at its scheduled
  time.
- `service_date`: the schedule's day the run belongs to. Past midnight, a
  run often belongs to the day before. Unknown for a run realtime adds
  without a day.
- `alerts`: the headers of the alerts in effect when it leaves.
- When realtime places the vehicle: `vehicle_latitude`,
  `vehicle_longitude`, `occupancy_status` and `current_status`.

The board looks ahead as far as it takes to find three departures: over
night, over a weekend or past a holiday.

#### Stop service alerts

- Only when the feed publishes service alerts.
- Shows how many alerts in effect now apply to the board, with what each
  says (`header`, `effect`, `severity`, `url`) in the `alerts` attribute.
- Its `alerts` attribute isn't recorded in history; see
  [Active alerts](#active-alerts).
- An alert applies when:
  - what it names together (a route, a direction, a stop) meets in a
    departure the board shows, scheduled or added by realtime;
  - it names only the station or one of its platforms, or only the agency;
  - or it names a run on the board.

#### Next vehicle

- A device tracker, only when the feed publishes vehicle positions.
- It shows the vehicle of the first departure realtime places, with its
  route, headsign, trip and occupancy (`route_id`, `route_name`,
  `headsign`, `trip_id`, `occupancy_status`).
- Unavailable while no departure has one.

### Trips

- The origin station and the destination station are each picked as a
  stop's station is (see [Picking the station](#picking-the-station)). The
  origin isn't offered as the destination, and each end gets every
  platform of its station.
- A feed with fewer than two stations with a position can't add a trip.
- Only runs you can board at the origin and leave at the destination are
  shown. Between stations with several platforms, a boarding reaching
  several destination platforms is one departure, at its earliest arrival.
- Each trip gets the same entities as a stop. Its departure sensors also
  have:
  - `scheduled_arrival` and `predicted_arrival` at the destination;
  - `is_first` and `is_last`: whether it is the first or last scheduled
    departure of its service day between the two stations.
- Its service alerts are those of a board of both stations narrowed to the
  routes serving both, and those on its departures. When no route serves
  both, only those on its departures.
- A trip can't be changed; remove it and add another.

### On-demand service

#### Picking the circle and routes

- Service that only drops off in the circle isn't shown.
- A person or device tracker is accepted without a position, or with no
  service in the schedule picking up near where it is now, since it may
  move where service is. A zone stays put, as a spot on the map does: it
  needs a position and service in the schedule picking up within the
  radius when it's picked.
- **Change routes** offers the routes picking up where it is now and the
  ones already picked, so a tracker or zone away from service, gone or
  without a position keeps its choice. With no routes picked, it can't be used
  while the tracker or zone can't be placed.

#### Next window

A timestamp: when service next picks up, or started while it is picking
up. Attributes:

- `window_end`, `route_id` and `route_name`.
- `pickup_type`: `regular`, `phone_agency` or `coordinate_with_driver`;
  empty when the schedule's value can't be read, which counts as picking
  up.
- `drop_off_type`: the same, or `none` when it doesn't drop off there.
- For each of pickup and drop-off that must be booked:
  `*_booking_earliest`, `*_booking_latest`, `*_phone_number`,
  `*_booking_url`, `*_info_url` and `*_message`.
- The message is the booking rule's pickup or drop-off message when only
  that side must be booked, and its general message when both must be (or
  the side has none).

#### Available now

A binary sensor: on while service is picking up.

#### Following the tracker or zone

Next window and Available now follow the tracker or zone as an area does
(see [Following a tracker](#following-a-tracker)), and are unavailable
while it can't be placed.

- On-demand service can't be pointed at another person, device tracker or
  zone: **Change routes** only changes its routes. If the one it follows is
  gone for good, remove the service and add it again.

### Nearby departures

#### Which stations it keeps

- The board keeps the stations with a stop within the radius, nearest first
  by the distance to their closest stop in it (stations as far away go by
  station ID).
- It shows every platform of each, also those outside the circle, as a stop
  does.
- A person or device tracker without a position now is accepted: it may
  get one later. A zone needs a position and a station within the radius,
  when the board is added or changed: neither it nor the stations move.
- A board's title includes its radius, such as "Alex nearby (500 m)"; two
  boards can follow one tracker with different radii or station counts.

#### Nearby entities

- Next departure, second departure and third departure (the last two are
  disabled at first): the soonest departures from all its stations
  together, with the same state and attributes as a stop's, plus
  `station_name`, `station_id` and `distance_m` (how far the departure's
  station is from the tracker, in whole meters).
- Nearest station: the nearest station's name. Attributes: `station_id` and
  `distance_m`.
- Service alerts, when the feed publishes service alerts: as on a stop
  showing every route, for the board's stations.

#### When the tracker moves

- The board follows the tracker as an area does (see
  [Following a tracker](#following-a-tracker); a zone, or a tracker
  reporting only the zone it's in, is placed at that zone's center). When
  it moves, the distances update at once.
- Its departures and service alerts are read with every
  [regular poll](#transit-departures), and between polls only when it
  keeps other stations than before. Until that read lands, departures of a
  station it no longer keeps aren't shown, and service alerts are unknown.
- Losing the tracker's position, or moving out of range of every station,
  reads nothing: the departures are hidden at once.
- While the tracker can't be placed, every entity of the board is
  unavailable.
- With stations in range but no departures, the departure sensors are
  unknown and the nearest station still shows; with no station in range,
  all its entities are unknown.
- A nearby board has no route or headsign filter and no next vehicle
  tracker.
- For how the tracker's position stays in Home Assistant, see
  [Positions](#positions).

## Alerts and repairs

### Active alerts

- A transit feed that publishes service alerts gets an **Active alerts**
  sensor on the feed's own device: how many alerts are in effect now.
- Its `alerts` attribute lists each one in full (`id`, `header`,
  `description`, `cause`, `effect`, `severity`, `url` and
  `active_periods`).
- The `alerts` attribute of the Active alerts and Service alerts sensors
  isn't recorded in history, because a large agency's alerts can exceed
  what the recorder keeps. The departure sensors' `alerts` attribute, which
  holds only alert headers, is recorded.

### API keys

If a catalog feed's realtime refuses its API key, or wants one the feed was
added without, Home Assistant asks for a key.

### Realtime updates are refused

- A realtime feed refusing requests a key can't fix raises a repair issue
  instead. That is one added by its URL, one the catalog lists without
  saying how it takes a key, or one the key never reaches because it sends
  the request on to another server.
- Departures show the schedule meanwhile, or are unavailable while a
  realtime URL refuses the user name and password in it.
- The issue goes once the feed answers again.

### The stops are gone

When a new schedule no longer has a stop's or trip's stations, its entities
become unavailable and a repair issue names it; it clears if the stations
come back.

### The schedule can't be read

- When trying again soon can't help, a repair issue says why, and the feed
  is tried once a day instead. That is when:
  - the catalog no longer lists the feed or a copy of its schedule;
  - it now lists the feed's ID as another kind of feed, such as a bike or
    scooter system;
  - it lists a schedule address the integration won't fetch;
  - the schedule's download is refused;
  - or the schedule can't be read until the producer publishes a new one.
- A feed already open keeps its schedule meanwhile.
- The issue goes once the schedule opens or updates again.

## Data and privacy

### Bike and scooter share data

- The integration polls every minute.
- Each GBFS file is re-read only once its `ttl` (counted from the file's
  `last_updated`) or its HTTP freshness lifetime lapses, whichever is
  shorter, so a file that updates less often than every minute is fetched
  less often.
- Vehicles are fetched only while the system has an area. If the vehicles
  can't be fetched, only the areas' sensors and trackers become
  unavailable, and no vehicles are shown on the map.

### Transit departures

- Transit departures are read every minute when the feed has realtime, else
  every 5 minutes.
- They are read again just after a board's first departure leaves or
  on-demand service starts or stops picking up, so the sensors move on at
  once.
- They are also read when on-demand service's tracker or zone moves, or a
  nearby board's tracker moves to other stations: right away, or, when
  departures were read for a move less than 10 seconds before or are being
  read at the time, 10 seconds after that read.
- If a realtime feed can't be read, departures show the schedule until it
  can, and the log says once when it stops working and once when it's back.
- For realtime feeds that refuse their API key or other requests, see
  [API keys](#api-keys) and
  [Realtime updates are refused](#realtime-updates-are-refused).

### Transit schedules

- Transit schedules are kept in `.cache/mobility_data` in your
  configuration directory, which backups leave out.
- Each is checked for a new version once a day and rebuilt only when it
  changed; removing the feed deletes it.
- If a schedule can't be downloaded, the catalog can't be read, or the
  daily check fails, the integration tries again in 15 minutes.
- When trying again soon can't help, the feed is tried once a day instead;
  see [The schedule can't be read](#the-schedule-cant-be-read).

### Positions

Positions never leave Home Assistant. For areas, the system's vehicle list
is downloaded whole and filtered locally. For nearby departures, the
schedule and realtime feeds are downloaded whole.
