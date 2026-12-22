"""Bounded distance-target circuit search for `switchback ride`, not a second router."""

from dataclasses import dataclass, replace
from itertools import islice, pairwise, permutations
from math import cos, pi, radians, sin

from .bicycle import (
    COST,
    SNAP_M,
    locations,
    metres,
    prove_candidate,
    road_mix,
    trace_candidate,
    validate_request,
    way_ids,
)
from .bike_source import check_coverage, check_date
from .graph import Withheld
from .route import coordinates

# Separate budgets for cheap geometry, exact edge walks and full extract scans.
MAX_ROUTES = 90
MAX_TRACES = 32
BATCH = 18
ROUNDS = 3
TOLERANCE = 0.10
ORIGIN_M = 10

# Search only: preserve ordinary stop routing, origin correlation and proof.
LOW_ROADS = dict(
    COST,
    costing_options={"bicycle": dict(COST["costing_options"]["bicycle"], use_roads=0)},
)


def xy(pin):
    return pin["lon"] * 1e6, pin["lat"] * 1e6


def resolve_origin(actor, origin):
    """Freeze one nearby bicycle access point before generating any via points."""
    pin = dict(origin, radius=SNAP_M, search_cutoff=SNAP_M)
    result = actor.locate(dict(COST, locations=[pin], verbose=True))[0]
    options = []
    for edge in result["edges"]:
        pt = edge["correlated_lon"] * 1e6, edge["correlated_lat"] * 1e6
        options.append((metres(xy(origin), pt), pt, edge))
    if not options or min(row[0] for row in options) > ORIGIN_M:
        raise Withheld("noCloseBicycleOrigin")
    nearest, point, _ = min(options, key=lambda row: row[0])
    ways = set()
    interior = False
    connected = False
    for distance, pt, edge in options:
        if distance > nearest + 2:
            continue
        if metres(pt, point) > 1:
            raise Withheld("ambiguousBicycleOrigin")
        ways.add(edge["edge_info"]["way_id"])
        interior |= 0 < edge["percent_along"] < 1
        connected |= min(edge["inbound_reach"], edge["outbound_reach"]) >= 50
    if interior and len(ways) > 1:
        raise Withheld("ambiguousBicycleOrigin")
    if not connected:
        raise Withheld("disconnectedBicycleOrigin")
    return point, ways


def junction(result, radius):
    """Prefer a nearby network vertex to a random driveway or mid-block U-turn."""
    centre = result["input_lon"] * 1e6, result["input_lat"] * 1e6
    choices = []
    for edge in result["edges"]:
        info = edge["edge"]
        kind = info["classification"]
        if (
            not info["access"]["bicycle"]
            or info["destination_only"]
            or min(edge["inbound_reach"], edge["outbound_reach"]) < 50
            or kind["use"] not in {"road", "living_street", "cycleway"}
        ):
            continue
        penalty = 0 if kind["use"] == "cycleway" else 80
        if kind["classification"] in {"trunk", "primary", "secondary"}:
            penalty += 120
        shape = list(coordinates(edge["edge_info"]["shape"]))
        for pt in (shape[0], shape[-1]):
            distance = metres(centre, pt)
            if distance <= radius:
                choices.append((distance + penalty, pt))
    if choices:
        _, (x, y) = min(choices)
        return {"lon": x / 1e6, "lat": y / 1e6}


def matrix_hint(legs):
    """Move generated pins to the base of exact out-and-back spurs, never the origin."""
    if not all(leg.get("shape") for leg in legs):
        return
    a, b, c = (list(coordinates(leg["shape"])) for leg in legs)
    if a[-1] != b[0] or b[-1] != c[0]:
        return
    for left, right in ((a, b), (b, c)):
        n = 0
        while n + 1 < min(len(left), len(right)) and left[-2 - n] == right[n + 1]:
            n += 1
        if n:
            del left[-n:]
            del right[:n]
        if min(len(left), len(right)) < 2:
            return
    return a + b[1:] + c[1:], (a[-1], b[-1])


def proposals(actor, area, origin, target):
    # Four staggered rings; at most a 49x49 bicycle matrix. Shortlist directed
    # triangles by estimated network distance, balanced legs and broad spread.
    # Matrix values are hints, never part of the proof or the returned distance.
    scale = 111195 * cos(radians(origin["lat"]))
    radius = min(900, target * 0.04)
    count = 8 if target > 40000 else 12
    probes = []
    for k, fraction in enumerate((0.175, 0.215, 0.25, 0.29)):
        for i in range(count):
            angle = (i + k / 4) * 2 * pi / count
            probes.append(
                dict(
                    lon=origin["lon"] + target * fraction * cos(angle) / scale,
                    lat=origin["lat"] + target * fraction * sin(angle) / 111195,
                    radius=min(90, radius / 2),
                    search_cutoff=radius,
                )
            )
    stops = [origin]
    for result in actor.locate(dict(COST, locations=probes, verbose=True)):
        pin = junction(result, radius)
        if pin and pin not in stops:
            try:
                check_coverage([pin], area)
            except Withheld:
                continue
            stops.append(pin)
    if len(stops) < 3:
        return
    pins = [dict(p, search_cutoff=SNAP_M) for p in stops]
    matrix = actor.matrix(
        dict(LOW_ROADS, sources=pins, targets=pins, shape_format="polyline6")
    )["sources_to_targets"]
    ranked, backup = [], []
    for i, j in permutations(range(1, len(stops)), 2):
        legs = matrix[0][i], matrix[i][j], matrix[j][0]
        if any(leg["distance"] is None for leg in legs):
            continue
        ratios = [leg["distance"] * 1000 / target for leg in legs]
        total = sum(ratios)
        # Allow extra distance *before* trimming; check the full geometry below.
        if not 0.87 <= total <= 1.32 or min(ratios) < 0.16 or max(ratios) > 0.60:
            continue
        a, b = stops[i], stops[j]
        cross = (a["lon"] - origin["lon"]) * (b["lat"] - origin["lat"]) - (
            a["lat"] - origin["lat"]
        ) * (b["lon"] - origin["lon"])
        spread = abs(cross) * scale * 111195 / target**2
        if spread <= 0.015:
            continue
        error = abs(total - 1)
        if error <= 0.13 and min(ratios) >= 0.18 and max(ratios) <= 0.48:
            backup.append((error - spread, i, j))
        hint = matrix_hint(legs)
        if hint:
            points, pair = hint
            stats = shape_stats(points, target)
            if stats:
                ranked.append((score(stats, target), pair))

    # Several probes can collapse onto the same junction. Route each directed
    # pair from scratch, spending any remaining calls on ordinary triangles.
    seen = set()
    for _, pair in sorted(ranked):
        if pair in seen:
            continue
        seen.add(pair)
        via = [{"lon": x / 1e6, "lat": y / 1e6} for x, y in pair]
        try:
            pins = locations([origin, *via, origin], area)
        except Withheld:
            continue
        yield Option(pins, [], [], low_roads=True)
    for _, i, j in sorted(backup):
        yield Option(locations([origin, stops[i], stops[j], origin], area), [], [])


def shape_stats(points, target):
    """Measure the actual closed polyline, never the triangle of search pins."""
    if len(points) < 4 or points[0] != points[-1] or points[0] in points[1:-1]:
        return None
    x0, y0 = points[0]
    length = repeat = twice_area = retrace = 0
    seen = set()
    for a, b in pairwise(points):
        d = metres(a, b)
        length += d
        segment = (a, b) if a < b else (b, a)
        if segment in seen:
            repeat += d
            retrace += d
            if retrace > min(400, target * 0.04):
                return None
        else:
            retrace = 0
        seen.add(segment)
        twice_area += (a[0] - x0) * (b[1] - y0) - (b[0] - x0) * (a[1] - y0)
    error = (length - target) / target
    if abs(error) > TOLERANCE or repeat > length * 0.06:
        return None
    # Signed area cancels opposing lobes; normalise to the circle's score of 1.
    area = abs(twice_area) * 0.111195**2 * cos(radians(y0 / 1e6)) / 2
    compactness = 4 * pi * area / length**2
    if compactness < 0.13:
        return None
    return {
        "targetKm": target / 1000,
        "errorPct": round(100 * error, 3),
        "repeatedMetres": round(repeat, 2),
        "compactness": round(compactness, 4),
    }


def road_penalty(main, major):
    return 1.2 * main + 1.6 * major


def native_penalty(legs):
    # Native classes and rounded edge km are hints for allocating proof slots.
    # Only OSM visits on a proved ride count for the final score and report.
    main = major = 0
    for _, edges, _, _ in legs:
        for edge in edges:
            kind = edge["road_class"]
            if kind in {"trunk", "primary", "secondary", "tertiary"}:
                main += edge["length"]
                if kind in {"trunk", "primary"}:
                    major += edge["length"]
    return road_penalty(main, major) * 1000 / sum(leg[3] for leg in legs)


def score(stats, length):
    # Lower is better. At like distance and shape, reward verified cycleways
    # and bicycle-permitted paths, and strongly penalise major road exposure.
    return (
        0.04 * abs(stats["errorPct"])
        + 4 * stats["repeatedMetres"] / length
        - 0.45 * stats["compactness"]
        + (
            road_penalty(
                stats.get("mainRoadMetres", 0), stats.get("primaryOrTrunkMetres", 0)
            )
            - 0.45 * stats.get("cyclePathMetres", 0)
        )
        / length
    )


@dataclass
class Option:
    pins: list
    excluded: list
    avoided: list
    low_roads: bool = False


def shortlist(actor, options, target, point):
    from valhalla import ValhallaError

    ranked, seen = [], set()
    for option in islice(options, MAX_ROUTES):
        try:
            cost = LOW_ROADS if option.low_roads else COST
            trip = actor.route(
                dict(cost, locations=option.pins, exclude_polygons=option.excluded)
            )["trip"]
        except ValhallaError:
            continue
        length = 1000 * trip["summary"]["length"]
        if abs(length - target) > target * (TOLERANCE + 0.025):
            continue
        points = []
        for leg in trip["legs"]:
            pts = list(coordinates(leg["shape"]))
            if points and points[-1] != pts[0]:
                break
            for pt in pts:
                if not points or points[-1] != pt:
                    points.append(pt)
        else:
            if points and metres(point, points[0]) <= 1 and tuple(points) not in seen:
                stats = shape_stats(points, target)
                if stats:
                    seen.add(tuple(points))
                    ranked.append((score(stats, length), option, trip))
    return sorted(ranked, key=lambda row: row[0])


def plan_loop(actor, source, origin, target_km):
    from valhalla import ValhallaError

    validate_request({"origin": origin, "targetKm": target_km})
    check_date(utc=source.snapshot.utc)
    check_coverage([origin], source.area)
    target = target_km * 1000
    point, ways = resolve_origin(actor, origin)

    options = proposals(actor, source.area, origin, target)
    best = None
    best_score = float("inf")
    for attempt in range(1, ROUNDS + 1):
        ranked = shortlist(actor, options, target, point)
        traced = []
        for geometry, option, trip in ranked[:MAX_TRACES]:
            try:
                legs, snaps = trace_candidate(actor, source, option.pins, trip)
            except (Withheld, ValueError, ValhallaError):
                continue
            ends = {legs[0][1][0]["way_id"], legs[-1][1][-1]["way_id"]}
            if max(snaps[0], snaps[-1]) > ORIGIN_M or not ends <= ways:
                continue
            priority = geometry + native_penalty(legs)
            traced.append((priority, (option, trip, legs, snaps)))
        if not traced:
            break
        traced.sort(key=lambda row: row[0])
        batch = [item for _, item in traced[:BATCH]]
        # Release the matrix generator, unused trips and walks before reading
        # the PBF, especially on long rides near the worker's memory limit.
        options = []
        del ranked, traced
        # One selected-ID source scan per round, never per proposal. A missing
        # way or node invalidates the search, not just the affected candidate.
        source.load(set().union(*(way_ids(item[2]) for item in batch)))
        for option, trip, legs, snaps in batch:
            try:
                ride, rejected = prove_candidate(
                    source, trip, legs, snaps, circuit=True
                )
            except Withheld:
                continue
            if rejected:
                boxes, reasons = option.excluded.copy(), option.avoided.copy()
                for visit, box in rejected:
                    if box not in boxes:
                        boxes.append(box)
                        reasons.append(visit)
                if len(option.excluded) < len(boxes) <= 64:
                    options.append(replace(option, excluded=boxes, avoided=reasons))
                continue
            stats = shape_stats(ride["points"], target)
            if stats:
                stats.update(road_mix(ride), originSnapM=round(snaps[0], 2))
                ride.update(
                    loop=stats,
                    graph=source.graph,
                    attempts=attempt,
                    avoided=option.avoided,
                )
                quality = score(stats, ride["metres"])
                if quality < best_score:
                    best, best_score = ride, quality
        del batch  # Don't keep this round's edge walks during the next search.
        # Don't abandon potentially better detours for a main-road-heavy ride
        # or one in the outer half of the distance tolerance. Keep the best
        # proved ride if none of the remaining retries can improve on it.
        if not options or (
            best
            and abs(best["metres"] - target) < target * TOLERANCE / 2
            and best["loop"]["primaryOrTrunkMetres"] < target * 0.05
        ):
            break
    return best or {"withheld": "noVerifiedLoop"}
