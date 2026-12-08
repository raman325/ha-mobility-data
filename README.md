# MobilityData (GTFS & GBFS) for Home Assistant

Shows how many shared bikes, e-bikes, scooters and other vehicles are
available at docking stations and in areas you choose, for any system that
publishes a [GBFS](https://gbfs.org) feed.

Transit feeds (GTFS) can be added too: the integration downloads and
indexes their schedules. Their stops, departures, alerts and vehicles come
in a later release; until then a transit feed has no entities.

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
whose files elsewhere refuse access can't be added. They are kept out of
the entry's ID and title.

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

- Only vehicles reported as not reserved and not disabled, and not past
  the time the feed says they're available until. A vehicle whose status
  the feed leaves out, or whose end of availability can't be read, isn't
  counted. Counts are taken at each poll, so a vehicle whose availability
  ends between two polls is counted until the next one.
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

Transit schedules are kept in `.cache/mobility_data` in your
configuration directory, which backups leave out. Each is checked for a new
version once a day and rebuilt only when it changed; removing the feed
deletes it. If a schedule can't be downloaded when Home Assistant starts,
the integration tries again every 15 minutes.

## Credits

The icon and logo are derived from MobilityData's logo in
[MobilityData/gtfs-validator](https://github.com/MobilityData/gtfs-validator),
under the Apache License 2.0. See
[BRAND-LICENSE.txt](custom_components/mobility_data/BRAND-LICENSE.txt) for
the source, the changes made and the license text. This integration isn't affiliated with or endorsed by
MobilityData; it uses their public catalog, the
[Mobility Database](https://mobilitydatabase.org).
