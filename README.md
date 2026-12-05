# MobilityData (GTFS & GBFS) for Home Assistant

Shows how many shared bikes, e-bikes, scooters and other vehicles are
available at docking stations and in areas you choose, for any system that
publishes a [GBFS](https://gbfs.org) feed.

Only GBFS (shared bikes, scooters, mopeds and cars) works today. Support
for GTFS (transit schedules) is coming.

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
  and the integration lists the systems whose box overlaps or lies within
  the box around your circle.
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

A system can be added if it lists docking stations or free-floating
vehicles. A seasonal system with no stations right now is fine. Systems
that refuse access (HTTP 401 or 403) can't be added, because the
integration doesn't support credentials for them.

## Change a system's URL

If a system moves its feed, open the system's entry and choose
**Reconfigure**, then enter the new auto-discovery URL. The URL must serve
the same system (the same GBFS `system_id`); a URL of a different system is
refused, so add that one as a new system instead. The stations and areas
you added are kept, and the system reloads with the new URL.

If the URL starts serving a different system, the entry fails to set up
and says so. Reconfigure it with the URL its system moved to, or remove it.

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

The icon and logo are derived from MobilityData's logo in
[MobilityData/gtfs-validator](https://github.com/MobilityData/gtfs-validator),
under the Apache License 2.0. See
[BRAND-LICENSE.txt](custom_components/mobility_data/BRAND-LICENSE.txt) for
the source, the changes made and the license text. This integration isn't affiliated with or endorsed by
MobilityData; it uses their public catalog, the
[Mobility Database](https://mobilitydatabase.org).
