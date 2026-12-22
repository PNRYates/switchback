"""Conservative bicycle policy for directed visits, independent of routing cost."""

from itertools import pairwise
from math import dist


class Blocked(Exception):
    """A fixed reason for excluding a particular section, never free-form OSM text."""


YES = {"yes", "designated", "official"}
ROADS = {
    "residential",
    "unclassified",
    "living_street",
    "service",
    "tertiary",
    "tertiary_link",
    "secondary",
    "secondary_link",
    "primary",
    "primary_link",
    "trunk",
    "trunk_link",
}
PATHS = {"footway", "pedestrian", "path", "track", "bridleway"}
USABLE = {
    "road",
    "cycleway",
    "pedestrian_crossing",
    "footway",
    "path",
    "alley",
    "turn_channel",
    "service_road",
    "living_street",
    "ramp",
    "parking_aisle",
}


def access(tags, forward):
    side = "forward" if forward else "backward"
    if any(
        key == "opening_hours"
        or key.startswith("opening_hours:")
        or (
            "conditional" in key.split(":")
            and key.split(":")[0]
            in {
                "access",
                "vehicle",
                "bicycle",
                "oneway",
                "restriction",
                "barrier",
                "locked",
            }
        )
        for key in tags
    ):
        raise Blocked("conditionalAccess")
    if tags.get("dismount", "no") != "no" or tags.get("bicycle:dismount", "no") != "no":
        raise Blocked("dismount")
    if tags.get("locked", "no") != "no" or tags.get("ford", "no") != "no":
        raise Blocked("barrier")
    if tags.get("highway") in {
        "steps",
        "elevator",
        "construction",
        "proposed",
        "ford",
    } or (
        tags.get("conveying", "no") != "no"
        or tags.get("impassable") == "yes"
        or tags.get("smoothness")
        in {"impassable", "horrible", "very_horrible", "very_bad"}
        or tags.get("motorroad") == "yes"
        or tags.get("surface") in {"sand", "mud", "deep_gravel", "ice", "snow"}
        or tags.get("sac_scale")
        or tags.get("winter_road") == "yes"
        or tags.get("construction")
    ):
        raise Blocked("notRideable")
    if "barrier" in tags and not (
        tags["barrier"] == "kerb" and tags.get("kerb") in {"flush", "lowered", "no"}
    ):
        raise Blocked("barrier")
    # Reject conflicting/restricted tags rather than speculating about an exemption.
    for vehicle in ("bicycle", "vehicle", "access"):
        for key in (vehicle, f"{vehicle}:{side}"):
            if key in tags and tags[key] not in YES:
                raise Blocked(
                    "dismount" if tags[key] == "dismount" else "restrictedAccess"
                )
    return tags.get(f"bicycle:{side}", tags.get("bicycle"))


def permission(tags, forward):
    bike = access(tags, forward)
    highway = tags.get("highway")
    if highway not in ROADS | PATHS | {"cycleway"} or tags.get("area") == "yes":
        raise Blocked("unsupportedWay")
    if tags.get("service") in {"driveway", "emergency_access", "drive-through"}:
        raise Blocked("restrictedAccess")
    one = tags.get(
        "oneway:bicycle",
        tags.get("oneway", "yes" if tags.get("junction") == "roundabout" else "no"),
    )
    if not (
        one in {"no", "false", "0"}
        or (forward and one in {"yes", "true", "1"})
        or (not forward and one == "-1")
    ):
        raise Blocked("wrongDirection")
    if bike:
        return "bicycle=" + bike
    if highway in PATHS or tags.get("footway") in {"sidewalk", "crossing"}:
        raise Blocked("unconfirmedPath")
    return "cycleway" if highway == "cycleway" else "road"


def native_access(edge):
    if edge["travel_mode"] != "bicycle" or edge.get("dismount"):
        raise Blocked("dismount")
    if edge["use"] not in USABLE or edge["traversability"] not in {"forward", "both"}:
        raise Blocked("unsupportedEdge")
    if edge.get("has_time_restrictions") or edge.get("restriction"):
        raise Blocked("conditionalAccess")


def _near(p, q):
    # PBF is E7; Valhalla graph storage and polyline6 can differ by one E6 unit.
    return max(abs(x - y) for x, y in zip(p, q)) <= 1.01


def _on(p, a, b):
    length = dist(a, b)
    if not length:
        return False
    x, y = b[0] - a[0], b[1] - a[1]
    u = max(0, min(1, ((p[0] - a[0]) * x + (p[1] - a[1]) * y) / length**2))
    return dist(p, (a[0] + u * x, a[1] + u * y)) <= 2


def span(points, refs, nodes, forward, clip_start, clip_end):
    """Locate a unique, consecutive, directed node run *on the traced way only*.

    A partial first/last segment can start/end between two OSM nodes. Check
    both bracketing nodes as well. No arbitrary projection, missing interior
    vertices, matching a neighbour, or just inferring direction from a bearing.
    """
    order = refs if forward else refs[::-1]
    matches = []
    for i in range(len(order) - len(points) + 1):
        # Reject most offsets before materialising a long run of nodes.
        if len(points) > 2 and not _near(points[1], nodes[order[i + 1]][0]):
            continue
        run = order[i : i + len(points)]
        xy = [nodes[n][0] for n in run]
        if not all(_near(a, b) for a, b in zip(points[1:-1], xy[1:-1])):
            continue
        if not (_near(points[0], xy[0]) or clip_start and _on(points[0], xy[0], xy[1])):
            continue
        if not (
            _near(points[-1], xy[-1]) or clip_end and _on(points[-1], xy[-2], xy[-1])
        ):
            continue
        # Essential for a one-segment visit whose two ends are both clipped.
        if any(
            (q[0] - p[0]) * (b[0] - a[0]) + (q[1] - p[1]) * (b[1] - a[1]) <= 0
            for (p, q), (a, b) in zip(pairwise(points), pairwise(xy))
            if p != q
        ):
            continue
        matches.append((run, xy))
    if len(matches) != 1:
        raise Blocked("ambiguousNodeSpan")
    run, xy = matches[0]
    # A stop is either at an actual node, or inside a specific node pair.
    start = run[0] if _near(points[0], xy[0]) else frozenset(run[:2])
    end = run[-1] if _near(points[-1], xy[-1]) else frozenset(run[-2:])
    return run, start, end
