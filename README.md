# MobilityData (GTFS & GBFS) for Home Assistant

For bike and scooter share systems that publish a [GBFS](https://gbfs.org)
feed, it shows how many shared bikes, e-bikes, scooters and other vehicles
are available at docking stations and in areas you choose. For transit
feeds (GTFS), it shows the next departures from the stations and trips you
choose, or from the stations nearest a person wherever they are, with
realtime predictions, service alerts and vehicle positions where the feed
publishes them, and when on-demand service (GTFS-Flex) is available where
you are.

The fine print for every section is in [docs/details.md](docs/details.md).

## Install

Go to **Settings → Marketplace** (formerly HACS), search for **MobilityData
(GTFS & GBFS)**, install it, and restart Home Assistant. Home Assistant
2026.12 or newer is required.

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=raman325&repository=ha-mobility-data&category=integration)

## Add a feed

Go to **Settings > Devices & services > Add integration > MobilityData (GTFS &
GBFS)** and choose one of:

- **Find feeds near a location.** Draw a circle on the map. Bike and
  scooter share systems, then transit feeds, whose coverage in the
  [Mobility Database](https://mobilitydatabase.org) catalog reaches into the
  circle are listed, nearest first. Pick one to add it.
- **Enter a bike or scooter share's GBFS URL**: the system's auto-discovery
  URL, usually ending in `gbfs.json`.
- **Enter a transit feed's GTFS URLs**: the schedule (a zip file) and,
  optionally, its GTFS Realtime trip updates, vehicle positions and service
  alerts. Use this for a feed that isn't in the catalog.

Good to know:

- A system or feed that needs a user name and password takes them in its
  URL, as `https://user:password@host/…`.
- When you add a catalog transit feed whose realtime feeds need an API key,
  you're asked for it. Realtime feeds that need an API key can't be added by
  their URLs.
- Adding a transit feed downloads and indexes its whole schedule, which for
  a large region can take a few minutes.
- If a bike or scooter share system moves its feed, open its entry and
  choose **Reconfigure**. Transit feeds can't be reconfigured: remove the
  feed and add it again.

More: [details](docs/details.md#add-a-feed).

## Bike and scooter share (GBFS)

### Stations

**Add bike & scooter station**, on the system's page, follows one docking station.

- Pick the station; those closest to your home are listed first, each with
  its address (when the system publishes a usable one) and its distance and
  direction from your home.
- The added station is called by its name and address, e.g.
  `DDOT Pin 158 · 1400 K St NW`.

| Entity | What it shows |
| --- | --- |
| Vehicles available | Vehicles available at the station |
| Docks available | Docks available (not for virtual stations) |
| Classic bikes, E-bikes, Cargo bikes, Scooters, Mopeds, Cars, Other vehicles | One count per vehicle group the system has |

More: [details](docs/details.md#stations).

### Areas

If the system publishes vehicles, **Add bike & scooter area** counts the
free-floating vehicles inside a circle. Choose one of:

- A person, device tracker or zone, and a radius: the area moves with it.
  A zone places it at the zone's center; its size is the radius you pick,
  not the zone's.
- A spot on the map, a radius and a name.

**Change area** later moves or renames a map area, gives a tracker area
another person, device tracker or zone or another radius, or shows or hides
the area's vehicles on the map.

| Entity | What it shows |
| --- | --- |
| Vehicles available | Free-floating vehicles inside the circle |
| One count per vehicle group | As for a station |
| Nearest vehicle | Distance from the circle's center to the closest counted vehicle; unknown when no vehicle is inside |
| Closest vehicle, 2nd closest vehicle, 3rd closest vehicle (device trackers) | Position of each of the three closest counted vehicles, with its distance, type and group, range, fuel and rental links; the 2nd and 3rd are disabled at first |

Vehicles parked at a station aren't counted in areas; the station's sensors
count them.

More: [details](docs/details.md#areas).

### Vehicles on the map

An area can show its free-floating vehicles on the map: tick **Show the
area's vehicles on the map** when adding the area, or change the area later.
Each vehicle appears on a map card that shows the `mobility_data` source:

```yaml
type: map
geo_location_sources:
  - mobility_data
```

The checkbox controls only these map events. The closest-vehicle trackers
are ordinary device trackers: the Map panel, or a map card with `show_all`,
shows the enabled ones whatever the checkbox, and their positions are
recorded like any tracker's.

Vehicles come and go with every ride, and Home Assistant records each one.
To keep them out of the recorder:

```yaml
recorder:
  exclude:
    domains:
      - geo_location
```

To leave out the closest-vehicle trackers too:

```yaml
recorder:
  exclude:
    domains:
      - geo_location
    entity_globs:
      - device_tracker.*_closest_vehicle
```

More: [details](docs/details.md#vehicles-on-the-map).

## Transit (GTFS)

### Stops

**Add transit stop**, on a transit feed's page, shows the next departures from a
station.

- Pick it from up to 25 stations nearest a zone (Home by default) or a spot
  on the map, nearest first, with distance and direction. A station with
  several platforms is one choice, and its board shows every platform.
- Then narrow the board to some routes, and to some headsigns (where the
  vehicle is going, as shown at the station); leave either empty for all.

**Change routes and headsigns** narrows it differently later.

| Entity | What it shows | Notable attributes |
| --- | --- | --- |
| Next departure | When it leaves | `route_name`, `headsign`, `delay_seconds`, `canceled`, `alerts` |
| Second departure, Third departure | The same, disabled at first | As above |
| Service alerts | How many alerts in effect now apply to the board | `alerts` |
| Next vehicle (device tracker) | The vehicle of the first departure realtime places | `route_name`, `headsign`, `trip_id`, `occupancy_status` |

Service alerts needs a feed that publishes service alerts, and Next vehicle
one that publishes vehicle positions.

More: [details](docs/details.md#stops).

### Trips

**Add transit trip** shows the next departures from one station to another.

- Pick the origin station, then the destination station, each from up to
  25 stations nearest a zone (Home by default) or a spot on the map, nearest
  first, with distance and direction. Each end gets every platform of its
  station.
- A trip can't be changed; remove it and add another.

| Entity | What it shows | Notable attributes |
| --- | --- | --- |
| Next departure | As on a stop | As on a stop, plus `scheduled_arrival`, `predicted_arrival`, `is_first`, `is_last` |
| Second departure, Third departure | As on a stop | As above |
| Service alerts | As on a stop, for a board of both stations narrowed to the routes serving both, plus those on its departures | `alerts` |
| Next vehicle (device tracker) | As on a stop | As on a stop |

More: [details](docs/details.md#trips).

### On-demand service

**Add on-demand service** shows when on-demand service (GTFS-Flex:
dial-a-ride, or a route that leaves its path on request) picks up in a
circle.

- A person, device tracker or zone and a radius, or a spot on the map, a
  radius and a name, as for an area.
- Narrow it to some of the routes picking up there.

**Change routes** narrows it differently later.

| Entity | What it shows | Notable attributes |
| --- | --- | --- |
| Next window | When service next picks up, or started while it is picking up | `window_end`, `route_name`, `pickup_type`, `drop_off_type`, booking details |
| Available now (binary sensor) | On while service is picking up | |

More: [details](docs/details.md#on-demand-service).

### Nearby departures

**Add nearby departures** shows the next departures from the stations
nearest a person, device tracker or zone, wherever it goes. Pick:

- The person, device tracker or zone.
- A radius (500 m at first).
- How many stations to keep (5 at first, up to 20).

**Change tracker, radius or stations** changes any of the three later.

| Entity | What it shows | Notable attributes |
| --- | --- | --- |
| Next departure | The soonest departure from all its stations together | As on a stop, plus `station_name`, `station_id`, `distance_m` |
| Second departure, Third departure | The same, disabled at first | As above |
| Nearest station | The nearest station's name | `station_id`, `distance_m` |
| Service alerts | As on a stop showing every route, for the board's stations | `alerts` |

A nearby board has no route or headsign filter and no next vehicle
tracker.

More: [details](docs/details.md#nearby-departures).

## Alerts and repairs

A transit feed that publishes service alerts gets an **Active alerts**
sensor on the feed's own device: how many alerts are in effect now, each
listed in full in its `alerts` attribute.

Transit feeds can raise these repair issues. Each goes away by itself once
the problem is gone.

| Repair issue | What it means |
| --- | --- |
| The schedule of *feed* can't be read | Trying again soon can't help, so the schedule is tried once a day |
| Realtime updates of *feed* are refused | A realtime feed refuses requests a new API key can't fix; departures show the schedule meanwhile |
| The stops of *stop or trip* are gone | A new schedule no longer has its stations; its entities are unavailable |

If a catalog feed's realtime refuses its API key, or wants one the feed was
added without, Home Assistant asks for a key instead.

More: [details](docs/details.md#alerts-and-repairs).

## Data and privacy

- Positions never leave Home Assistant: a system's vehicle list is
  downloaded whole and filtered locally, and a transit feed's schedule and
  realtime feeds are downloaded whole.
- The integration polls every minute. A GBFS file that updates less often
  than every minute is fetched less often. Transit departures are read
  every minute when the feed has realtime, else every 5 minutes.
- Transit schedules are kept in `.cache/mobility_data` in your
  configuration directory, which backups leave out, and checked for a new
  version once a day.

More: [details](docs/details.md#data-and-privacy).

## Credits

The icon and logo are derived from MobilityData's logo in
[MobilityData/gtfs-validator](https://github.com/MobilityData/gtfs-validator),
under the Apache License 2.0. See
[BRAND-LICENSE.txt](custom_components/mobility_data/BRAND-LICENSE.txt) for
the source, the changes made and the license text. This integration isn't affiliated with or endorsed by
MobilityData; it uses their public catalog, the
[Mobility Database](https://mobilitydatabase.org).
