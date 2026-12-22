"""Route validation and atomic GPX export."""

import json
import os
import subprocess
import sys
from itertools import accumulate, pairwise
from math import asin, cos, dist, radians, sin, sqrt
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET

# Isolated native worker (-BI); never import from a data directory.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from switchback.bike_access import Blocked, access, native_access, permission, span
from switchback.bike_source import check_coverage, check_date, local_inputs
from switchback.graph import Withheld, active
from switchback.route import Leg, compact_walk, coordinates, number, require


def unique(pairs):
    require(len(dict(pairs)) == len(pairs))
    return dict(pairs)


COST = {
    "costing": "bicycle",
    "costing_options": {
        "bicycle": {
            "bicycle_type": "road",
            "use_roads": 0.2,
            "avoid_bad_surfaces": 1,
            "use_ferry": 0,
        }
    },
    "units": "kilometers",
}
SNAP_M = 35
MAX_ATTEMPTS = 5
CREDIT = (
    "© OpenStreetMap contributors — https://www.openstreetmap.org/copyright (ODbL 1.0)"
)


def metres(p, q):
    x, y, u, v = (radians(n / 1e6) for n in (*p, *q))
    return 12742000 * asin(
        sqrt(sin((v - y) / 2) ** 2 + cos(y) * cos(v) * sin((u - x) / 2) ** 2)
    )


def validate_stops(stops, *, minimum=2):
    require(isinstance(stops, list) and minimum <= len(stops) <= 20)
    require(
        all(
            isinstance(p, dict)
            and set(p) == {"lon", "lat"}
            and all(number(c) for c in p.values())
            for p in stops
        )
    )
    # Cheap rejection only, rounded out from the PBF header. Neither this nor
    # a point inside an admin polygon is evidence of an accessible road.
    if not all(
        140.99 <= p["lon"] <= 160.08 and -37.76 <= p["lat"] <= -28.13 for p in stops
    ):
        raise Withheld("outsideCoverage")


def validate_request(request):
    if isinstance(request, dict):
        require(set(request) == {"origin", "targetKm"})
        validate_stops([request["origin"]], minimum=1)
        target = request["targetKm"]
        require(number(target))
        if not 5 <= target <= 60:
            raise Withheld("loopDistanceOutOfRange")
    else:
        validate_stops(request)


def locations(stops, area=None):
    validate_stops(stops)
    check_coverage(stops, area)
    return [
        dict(p, type="break", name=str(i + 1), search_cutoff=SNAP_M)
        for i, p in enumerate(stops)
    ]


def traced_leg(actor, leg, area=None):
    shape = leg["shape"]
    trace = actor.trace_attributes(
        dict(COST, encoded_polyline=shape, shape_match="edge_walk")
    )
    if trace["shape"] != shape:
        raise Withheld("differentShape")
    pts = list(coordinates(shape))
    check_coverage([{"lon": x / 1e6, "lat": y / 1e6} for x, y in pts], area, line=True)
    edges = trace["edges"]
    require(
        all(
            type(e["id"]) is int
            and e["id"] >= 0
            and type(e["forward"]) is bool
            and type(e["way_id"]) is int
            and e["way_id"] > 0
            for e in edges
        )
    )
    # Validate original edge and manoeuvre coverage before removing exact duplicates.
    clean, remapped = compact_walk(leg, edges, pts)
    wire = dict(
        clean,
        edges=[
            (e["begin_shape_index"], e["end_shape_index"], e["way_id"])
            for e in remapped
        ],
    )
    if area is None:
        Leg.parse(wire)
    else:
        # Use a local frame for this leg's structural checks, never for distance or snaps.
        x0, y0 = (c / 1e6 for c in pts[0])
        x_scale = 111195 * cos(radians(y0))
        Leg.parse(wire, projector=lambda x, y: ((x - x0) * x_scale, (y - y0) * 111195))
    segments = [metres(p, q) for p, q in pairwise(pts)]
    require(all(d < 10000 for d in segments))
    length = sum(segments)
    reported = leg["summary"]["length"]
    require(
        number(reported)
        and reported > 0
        and abs(length - reported * 1000) <= max(3, length * 0.025)
    )
    return pts, edges, remapped, length


def polygon(points):
    # A small box on the longest segment of this exact visit. Exclusions are
    # search hints only. The entire replacement gets a fresh independent proof.
    a, b = max(pairwise(points), key=lambda pair: dist(*pair))
    x, y = ((p + q) / 2 for p, q in zip(a, b))
    return [
        [(x + u) / 1e6, (y + v) / 1e6]
        for u, v in ((-3, -3), (3, -3), (3, 3), (-3, 3), (-3, -3))
    ]


class LegFailure(Withheld):
    def __init__(self, reason, leg):
        super().__init__(reason)
        self.leg = leg


def prove(source, history, edge, section, first, last):
    way, forward = edge["way_id"], edge["forward"]
    tags, refs = source.ways[way]
    basis = permission(tags, forward)
    native_access(edge)
    for key, allowed in (
        ("source_percent_along", first),
        ("target_percent_along", last),
    ):
        if key in edge:
            require(allowed and number(edge[key]) and 0 <= edge[key] <= 1)
    run, start, end = span(
        section,
        refs,
        source.nodes,
        forward,
        "source_percent_along" in edge,
        "target_percent_along" in edge,
    )
    for ref in run:
        access(source.nodes[ref][1], forward)
    if history:
        prev, _, node = history[-1]
        if start != node or (not isinstance(node, int) and prev != way):
            raise Blocked("brokenNodeChain")
        if source.restricted(history, (way, forward)):
            raise Blocked("restrictedTurn")
    if history and history[-1][:2] == (way, forward):
        history.pop()
    history.append((way, forward, end))
    proof = {"permission": basis, "highway": tags["highway"], "nodes": len(run)}
    if tags["highway"].removesuffix("_link") in MAIN:
        # Labels are untrusted map data, never route instructions or GPX text.
        label = tags.get("name") or tags.get("ref") or ""
        if label.isprintable() and 0 < len(label.strip()) <= 100:
            proof["roadName"] = label.strip()
    return proof, start


MAJOR = {"trunk", "primary"}
MAIN = MAJOR | {"secondary", "tertiary"}


def road_mix(ride, *, details=False):
    """Use only proved track spans, including partial first and last ways."""
    lengths = (metres(a, b) for a, b in pairwise(ride["points"]))
    distances = list(accumulate(lengths, initial=0))
    cycle = main = major = 0
    stretches = []
    previous = None
    for visit in ride["visits"]:
        start, end = distances[visit["first"]], distances[visit["last"]]
        length = end - start
        road = visit["highway"]
        highway = road.removesuffix("_link")
        if highway in {"cycleway", "path", "footway", "pedestrian"}:
            cycle += length
        if highway not in MAIN:
            previous = None
            continue
        main += length
        if highway in MAJOR:
            major += length
        if not details:
            continue
        name = visit.get("roadName")
        # Do not join unrelated unnamed roads, U-turns or separate traversals.
        key = (road, name or visit["way"], visit["leg"])
        i = visit["first"]
        backtrack = (
            0 < i < len(distances) - 1
            and ride["points"][i - 1] == ride["points"][i + 1]
        )
        if key == previous and not backtrack and stretches[-1]["toM"] == start:
            stretches[-1]["toM"] = end
        else:
            stretches.append(dict(name=name, highway=road, fromM=start, toM=end))
        previous = key
    result = {
        "cyclePathMetres": round(cycle, 2),
        "mainRoadMetres": round(main, 2),
        "primaryOrTrunkMetres": round(major, 2),
    }
    if details:
        # Highlight the longest major stretches first, then other main roads.
        def priority(s):
            return (s["highway"].removesuffix("_link") in MAJOR, s["toM"] - s["fromM"])

        top = sorted(stretches, key=priority, reverse=True)[:6]
        result["highlights"] = [
            s
            | dict(
                fromM=round(s["fromM"]),
                toM=round(s["toM"]),
                metres=round(s["toM"] - s["fromM"]),
            )
            for s in sorted(top, key=lambda s: s["fromM"])
        ]
        result["otherStretches"] = len(stretches) - len(top)
    return result


def trace_candidate(actor, source, pins, trip):
    """Exact walks and snaps first; allow batching the expensive source scan."""
    require(
        trip["units"] == "kilometers"
        and len(trip["legs"]) == len(pins) - 1
        and len(trip["locations"]) == len(pins)
    )
    for i, (p, q) in enumerate(zip(pins, trip["locations"])):
        require(
            q["type"] == "break"
            and q["name"] == p["name"]
            and q["original_index"] == i
            and all(abs(q[key] - p[key]) <= 1e-6 for key in ("lon", "lat"))
        )
    legs, snaps = [], []
    for i, leg in enumerate(trip["legs"]):
        try:
            walk = traced_leg(actor, leg, source.area)
        except Withheld as exc:
            raise LegFailure(str(exc), i + 1) from None
        pts = walk[0]
        for p, q in zip(pins[i : i + 2], (pts[0], pts[-1])):
            snap = metres((p["lon"] * 1e6, p["lat"] * 1e6), q)
            if snap > SNAP_M:
                raise LegFailure("stopTooFar", i + 1)
            snaps.append(snap)
        if legs and legs[-1][0][-1] != pts[0]:
            raise LegFailure("brokenStop", i + 1)
        legs.append(walk)
    if (
        all(pins[0][k] == pins[-1][k] for k in ("lon", "lat"))
        and legs[0][0][0] != legs[-1][0][-1]
    ):
        raise Withheld("brokenReturn")
    return legs, snaps


def way_ids(legs):
    return {e["way_id"] for _, edges, _, _ in legs for e in edges}


def prove_candidate(source, trip, legs, snaps, *, circuit=False):
    track, visits, breaks, rejected, history = [], [], [0], [], []
    origin = None
    for i, (pts, edges, remapped, _) in enumerate(legs):
        offset = max(0, len(track) - 1)
        leg = trip["legs"][i]
        for j, (edge, clean) in enumerate(zip(edges, remapped)):
            way, forward = edge["way_id"], edge["forward"]
            a, b = edge["begin_shape_index"], edge["end_shape_index"]
            section = pts[a : b + 1]
            visit = {
                "leg": i + 1,
                "edge": edge["id"],
                "way": way,
                "forward": forward,
                "first": offset + clean["begin_shape_index"],
                "last": offset + clean["end_shape_index"],
            }
            try:
                proof, start = prove(
                    source, history, edge, section, j == 0, j == len(edges) - 1
                )
                if i == j == 0:
                    origin = start
                visits.append(visit | proof)
            except Blocked as err:
                rejected.append((dict(visit, reason=str(err)), polygon(section)))
                history.clear()  # No inference across a rejected section.
        # Unlocated native warnings are not safe to turn into guessed exclusions.
        if not rejected and (
            leg["summary"]["has_time_restrictions"]
            or leg["summary"]["has_ferry"]
            or any(m["travel_mode"] != "bicycle" for m in leg["maneuvers"])
        ):
            raise LegFailure("nonCyclingOrTimedLeg", i + 1)
        for pt in pts:
            if not track or pt != track[-1]:
                track.append(pt)
        breaks.append(len(track) - 1)
    if circuit and not rejected:
        # Coincident coordinates alone do not close a ride on stacked ways.
        way, _, end = history[-1]
        if (
            track[0] != track[-1]
            or origin != end
            or (not isinstance(end, int) and way != visits[0]["way"])
        ):
            raise Withheld("brokenReturn")
    return {
        "points": track,
        "breaks": breaks,
        "visits": visits,
        "maxSnapM": round(max(snaps), 2),
        "metres": round(sum(leg[3] for leg in legs), 2),
        "sourceUTC": source.snapshot.utc,
        "release": source.snapshot.key,
    }, rejected


def candidate(actor, source, pins, exclusions):
    trip = actor.route(dict(COST, locations=pins, exclude_polygons=exclusions))["trip"]
    legs, snaps = trace_candidate(actor, source, pins, trip)
    source.load(way_ids(legs))
    return prove_candidate(source, trip, legs, snaps)


def plan(actor, source, stops):
    from valhalla import ValhallaError

    check_date(utc=source.snapshot.utc)
    pins = locations(stops, source.area)
    excluded, reasons = [], []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result, rejected = candidate(actor, source, pins, excluded)
        except Withheld as exc:
            if isinstance(exc, LegFailure):
                reasons.append({"leg": exc.leg, "reason": str(exc)})
            return {"withheld": str(exc), "sections": reasons}
        except ValhallaError:
            return {"withheld": "noExactBicycleRoute", "sections": reasons}
        except (ValueError, KeyError, TypeError, IndexError, OverflowError):
            return {"withheld": "invalidBicycleRoute", "sections": reasons}
        if not rejected:
            return dict(result, graph=source.graph, attempts=attempt, avoided=reasons)
        count = len(excluded)
        for visit, box in rejected:
            if box not in excluded:
                excluded.append(box)
                reasons.append(visit)
        if len(excluded) == count or len(excluded) > 64:
            break
    return {"withheld": "blockedSections", "sections": reasons}


def gpx(ride):
    root = ET.Element(
        "gpx",
        xmlns="http://www.topografix.com/GPX/1/1",
        version="1.1",
        creator="Switchback",
    )
    meta = ET.SubElement(root, "metadata")
    ET.SubElement(
        meta, "desc"
    ).text = f"{CREDIT}. OSM extract {ride['sourceUTC']}; Valhalla 3.9.3."
    ET.SubElement(meta, "link", href="https://www.openstreetmap.org/copyright")
    points = ride["points"]

    def point(parent, tag, xy):
        return ET.SubElement(
            parent, tag, lon=f"{xy[0] / 1e6:.6f}", lat=f"{xy[1] / 1e6:.6f}"
        )

    for i, index in enumerate(ride["breaks"]):
        ET.SubElement(point(root, "wpt", points[index]), "name").text = f"Stop {i + 1}"
    track = ET.SubElement(root, "trk")
    ET.SubElement(track, "name").text = "Bicycle ride"
    ET.SubElement(track, "type").text = "cycling"
    segment = ET.SubElement(track, "trkseg")
    for xy in points:
        point(segment, "trkpt", xy)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def export(stream, output, evidence=False):
    """No coordinates in argv/diagnostics; no overwrite or partial GPX on failure."""
    output = Path(output)
    if output.suffix.lower() != ".gpx" or os.path.lexists(output):
        return {"withheld": "needNewGpxPath"}
    try:
        raw = stream.read(16385)
        require(len(raw) <= 16384)
        request = json.loads(raw, object_pairs_hook=unique)
        validate_request(request)
    except Withheld as exc:
        return {"withheld": str(exc)}
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"withheld": "invalidStops"}
    try:
        child = subprocess.run(
            [sys.executable, "-BI", __file__],
            input=json.dumps(request).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=True,
        )
        ride = json.loads(child.stdout)
    except subprocess.TimeoutExpired:
        return {"withheld": "timeout"}
    except (OSError, subprocess.CalledProcessError, ValueError):
        return {"withheld": "routerUnavailable"}
    if "withheld" not in ride:
        ride["roads"] = road_mix(ride, details=True)
    return _finish(ride, output, evidence)


def _finish(ride, output, evidence):
    if "withheld" in ride:
        return ride
    try:
        with NamedTemporaryFile(dir=output.parent) as fp:
            fp.write(gpx(ride))
            fp.flush()
            snapshot = active()
            if ride["release"] != snapshot.key or ride["sourceUTC"] != snapshot.utc:
                raise Withheld("bikeReleaseChanged")
            check_date(utc=snapshot.utc)
            os.link(fp.name, output)
    except Withheld as exc:
        return {"withheld": str(exc)}
    except OSError:
        return {"withheld": "outputUnavailable"}
    ride["points"] = len(ride["points"])
    if not evidence:
        ride["visits"] = len(ride["visits"])
    ride["credit"] = CREDIT
    return ride


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin, object_pairs_hook=unique)
        validate_request(request)
        if isinstance(request, dict):
            from switchback.bike_loop import plan_loop

            origin = request["origin"]
            answer = plan_loop(*local_inputs([origin]), origin, request["targetKm"])
        else:
            answer = plan(*local_inputs(request), request)
    except Withheld as exc:
        answer = {"withheld": str(exc)}
    except (OSError, ImportError, ValueError, RuntimeError):
        answer = {"withheld": "bikeDataUnavailable"}
    print(json.dumps(answer, allow_nan=False))
