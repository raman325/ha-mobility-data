# General Bikeshare Feed Specification (GBFS) for Home Assistant

Shows how many shared bikes, e-bikes, scooters and other vehicles are
available at docking stations and in areas you choose, for any system that
publishes a [GBFS](https://gbfs.org) feed.

## Install

Until the integration is listed in the Home Assistant Marketplace, add this
repository as a custom repository in HACS (category: Integration), install
**General Bikeshare Feed Specification (GBFS)**, and restart Home Assistant.
Home Assistant 2026.12 or newer is required.

## Add a system

Go to **Settings > Devices & services > Add integration > General Bikeshare
Feed Specification (GBFS)** and enter the system's auto-discovery URL
(usually ending in `gbfs.json`). The [Mobility Database](https://mobilitydatabase.org)
lists these URLs, and its Home Assistant integration can offer systems for
you to add. A pending offer doesn't stop you from adding a system by hand.

A system can be added if it lists docking stations or free-floating
vehicles. A seasonal system with no stations right now is fine. Systems
that refuse access (HTTP 401 or 403) can't be added, because the
integration doesn't support credentials.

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
home is placed at home. If the tracker reports neither coordinates nor a
zone (a person away without GPS), is unknown or unavailable, or is deleted,
the area's sensors are unavailable until it can be placed again. If the
tracker's entity ID is renamed, the area's sensors are unavailable until a
tracker with that entity ID exists again or you pick another tracker.
Positions never leave Home Assistant: the system's vehicle list is
downloaded whole and filtered locally.

A tracker area's title includes its radius, such as "Alex (500 m)". Its
entity IDs keep the radius from when the area was added, because Home
Assistant doesn't rename entity IDs when the title changes.

### What is counted

- Only vehicles reported as not reserved and not disabled. A vehicle whose
  status the feed leaves out isn't counted.
- Vehicles parked at a station aren't counted in areas. The station's
  sensors count them.
- There are no per-vehicle entities: GBFS rotates vehicle IDs after each
  trip.

## Data

The integration polls every minute. Each GBFS file is re-read only once its
`ttl` (counted from the file's `last_updated`) or its HTTP freshness
lifetime lapses, whichever is shorter, so a file that updates less often
than every minute is fetched less often. Vehicles are fetched only while
the system has an area. If the vehicles can't be fetched, only the area
sensors become unavailable.

## Credits

The icon is the Material Design Icons `bike` icon (Apache License 2.0).
