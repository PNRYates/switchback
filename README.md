# Switchback

**Switchback is an offline cycling route planner for NSW and the ACT.** It runs on the Linux command line and turns a starting point and a target distance into a GPX track you can load onto a bike computer.

I built it for rides where I know how far I want to go but have no particular destination in mind. Instead of picking a series of turns on a map and checking the distance after each change, I can ask for a 20 km circuit from a nearby junction. Switchback picks intermediate stops, finds a way back and checks the resulting roads and paths against OpenStreetMap bicycle access rules.

![A Sydney loop requested at 20 km, returned at 19.78 km with no repeated segments](examples/loop.png)

[Example request](examples/request.json) · [Route report](examples/result.json) · [Search algorithm](switchback/bike_loop.py) · [Tests](https://github.com/PNRYates/switchback/actions/workflows/tests.yml)

## Planning a ride

**For a loop**, give Switchback one location and a target of 5–60 km. It looks for a circuit that finishes where it started, stays within 10% of the requested distance and limits how much ground you cover twice.

**For a ride with a destination**, supply 2–20 stops in order. For example, you can plan a ride from a station to a café via a particular park. The same bicycle access checks apply to each leg.

A successful search gives you two things. The **GPX file** contains the track to follow. The **route report** tells you how much of the ride follows cycleways, permitted paths and main roads. It highlights specific stretches of major roads so you can decide whether you actually want to ride them. If the planner can't verify a route, it explains why and leaves the output file untouched.

## A 20 km ride in Sydney

The [example request](examples/request.json) starts at the junction of Grandview Street and Alma Street in Pymble. The planner found a path where it couldn't confirm bicycle access, excluded that section and tried again.

The [result](examples/result.json) was a **19.78 km circuit with no repeated segments**. It included 3.91 km on cycleways or bicycle-permitted paths and 3.02 km on primary or trunk roads. One stretch of Delhi Road accounted for 2.35 km of that last figure. That's useful to know before loading the track onto a bike computer, especially if you're looking for a quiet ride.

## Try it without downloading a map

Linux, Python 3.12. The demo builds a fictional street grid, runs the native router and writes a GPX to a fresh temporary directory. It exercises the same code as the Sydney run. The geometry is fictional and only useful for testing.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
bash examples/demo.sh
```

## How the search works

1. **Pick promising turns.** Snap to a nearby bicycle edge and probe junctions on four rings. A Valhalla distance matrix narrows the search before the more expensive route calculations.
2. **Reject bad shapes.** Recompute each shortlisted route. Reject open loops, long backtracks, over 6% repeated distance and lengths more than 10% off target. A compactness check catches narrow out-and-back shapes.
3. **Check the actual track.** Trace the geometry back to directed edges. [Check access](switchback/bike_access.py) against the corresponding OpenStreetMap ways, nodes and turn restrictions, including across waypoint boundaries.
4. **Retry or stop.** Exclude blocked sections and search again for up to three rounds. If no candidate passes, return a reason and leave the output path untouched.

The bounded search trades completeness for predictable work. A failed search doesn't establish that no loop exists. The road preference affects ranking, not a hard limit on time spent on busy roads.

## Use a local map

Use a recent [NSW and ACT extract](https://download.geofabrik.de/australia-oceania/australia/new-south-wales.html) or a smaller Sydney extract retaining complete ways and restrictions. Supply the **source timestamp** in UTC, within 30 days. A smaller extract speeds up the integrity check and OSM scans. Leave room for the source copy and routing tiles.

```bash
# Set PBF and SOURCE_UTC to the local file and its ISO 8601 timestamp.
python -m switchback build "$PBF" --utc "$SOURCE_UTC"
python -m switchback ride ride.gpx < examples/request.json
```

For another route, edit the coordinates in the request. Map coverage depends on the supplied file. The build creates a new directory at `./map`. To keep several extracts, set `SWITCHBACK_DATA` to a different directory before building and use the same setting when planning.

The planner runs offline. GPX files contain coordinates. Requests go through stdin and existing tracks are never overwritten. Incomplete tags, changed signs and closures can all make a route unsuitable.

## Verification

`python -m unittest` runs the policy and geometry tests with the standard library. CI also builds and routes on the synthetic grid. The example report uses a Greater Sydney clip of the 18 December 2026 Geofabrik extract and Valhalla 3.9.3. Results will change with the map.

Map and example routing data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Routing by [Valhalla](https://github.com/valhalla/valhalla). No routing tiles or OSM extracts are bundled.
