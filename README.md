# Switchback

Give it a starting point and a distance. Get a cycling loop you can load onto a bike computer, plus a breakdown of where it takes you.

![A Sydney loop requested at 20 km, returned at 19.78 km with no repeated segments](examples/loop.png)

[Example request](examples/request.json) · [Route report](examples/result.json) · [Search algorithm](switchback/bike_loop.py) · [Tests](https://github.com/PNRYates/switchback/actions/workflows/tests.yml)

## Why a loop is harder than a route

The easiest way to ride 20 km is to ride 10 km and turn around. I wanted a circuit. Switchback looks for a way home that avoids repeating the outward ride and checks whether the map supports cycling on each section.

In the Sydney example, the first search found a path without confirmed bicycle access. The second avoided it and returned a **19.78 km loop with zero repeated metres**. The result still included **3.02 km of primary or trunk roads**. That's why the report shows road exposure alongside distance. Mapped access says little about traffic or comfort.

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

Edit the request for a different public junction and a target of 5–60 km. An ordered list of 2–20 longitude/latitude objects also works for point-to-point rides. Map coverage depends on the supplied file. Each build needs an empty destination path that doesn't already exist. Set `SWITCHBACK_DATA` to use a different path from `./map`.

The planner runs offline. GPX files contain coordinates. Requests go through stdin and existing tracks are never overwritten. Incomplete tags, changed signs and closures can all make a route unsuitable.

## Verification

`python -m unittest` runs the policy and geometry tests with the standard library. CI also builds and routes on the synthetic grid. The example report uses a Greater Sydney clip of the 18 December 2026 Geofabrik extract and Valhalla 3.9.3. Results will change with the map.

Map and example routing data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Routing by [Valhalla](https://github.com/valhalla/valhalla). No routing tiles or OSM extracts are bundled.
