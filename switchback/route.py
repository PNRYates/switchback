"""Directed, immutable route geometry. Distances in metres, bearings clockwise from north."""

import itertools
from dataclasses import dataclass
from math import atan2, degrees, dist, isfinite

Point = tuple[float, float]


def require(ok, message="invalid route"):
    if not ok:
        raise ValueError(message)


def number(x):
    return type(x) in (int, float) and isfinite(x)


def project(lon, lat) -> Point:
    # Sydney local frame for geometry tests.
    require(
        number(lon) and number(lat) and 149 < lon < 153 and -36 < lat < -32,
        "not Sydney area",
    )
    return (lon - 151.14) * 92600, (lat + 33.74) * 111200


def geographic(x, y):
    return 151.14 + x / 92600, -33.74 + y / 111200


def bearing(dx, dy):
    return degrees(atan2(dx, dy)) % 360


def coordinates(shape):
    """Decode polyline6 without projecting or rounding: integer (lon, lat) pairs."""
    require(isinstance(shape, str) and shape, "empty shape")
    i = 0
    coord = [0, 0]
    while i < len(shape):
        for axis in range(2):
            n = 0
            for shift in range(0, 31, 5):
                require(i < len(shape) and 63 <= ord(shape[i]) <= 126, "bad polyline")
                v = ord(shape[i]) - 63
                i += 1
                n |= (v & 31) << shift
                if v < 32:
                    break
            else:
                raise ValueError("polyline overflow")
            coord[axis] += (n >> 1) ^ -(n & 1)
        yield coord[1], coord[0]


def decode(shape, *, projector=project):
    for lon, lat in coordinates(shape):
        yield projector(lon / 1e6, lat / 1e6)


def polyline(points):
    previous, encoded = [0, 0], []
    for lon, lat in points:
        for i, coord in enumerate((lat, lon)):
            delta, previous[i] = coord - previous[i], coord
            v = (delta << 1) ^ (delta >> 31)
            while v >= 32:
                encoded.append(chr((v & 31) + 95))
                v >>= 5
            encoded.append(chr(v + 63))
    return "".join(encoded)


def compact_walk(leg, edges, points):
    """Rebase an exact native walk, never an untrusted replay event.

    Validate coverage in the *original* index space first: a gap or overlap
    across a repeated vertex would otherwise become invisible. A turn or edge
    consisting only of duplicates cannot be represented by the wire contract.
    """
    unique, indices = [], []
    for point in points:
        if not unique or point != unique[-1]:
            unique.append(point)
        indices.append(len(unique) - 1)
    require(len(unique) >= 2 and polyline(points) == leg["shape"], "bad native shape")
    # This adapter requests break-only directions. Other shape-indexed data
    # (e.g. incidents or per-segment attributes) would need its own rebasing.
    require(leg.keys() <= {"shape", "maneuvers", "summary"}, "unknown native data")
    last = len(points) - 1

    def remap(rows, terminal=False):
        result, expected = [], 0
        for i, row in enumerate(rows):
            a, b = row["begin_shape_index"], row["end_shape_index"]
            arrival = terminal and i == len(rows) - 1
            require(
                type(a) is int and type(b) is int and expected == a <= b <= last,
                "broken native coverage",
            )
            if arrival:
                require(
                    a == b == last and row["length"] == 0 and row.get("time", 0) == 0,
                    "bad native arrival",
                )
            else:
                require(indices[a] < indices[b], "collapsed native span")
            result.append(
                dict(row, begin_shape_index=indices[a], end_shape_index=indices[b])
            )
            expected = b
        require(expected == last, "partial native coverage")
        return result

    return (
        dict(leg, shape=polyline(unique), maneuvers=remap(leg["maneuvers"], True)),
        remap(edges),
    )


@dataclass(frozen=True)
class Leg:
    points: tuple[Point, ...]
    chain: tuple[float, ...]
    visits: tuple[
        tuple[int, int | None], ...
    ]  # per segment: (edge occurrence, OSM way)
    steps: tuple[float, ...]
    instructions: tuple[str, ...]

    @classmethod
    def parse(cls, leg, *, projector=project):
        pts = tuple(decode(leg["shape"], projector=projector))
        end = len(pts) - 1
        require(end > 0)
        chain = [0.0]
        for a, b in itertools.pairwise(pts):
            length = dist(a, b)
            require(0 < length < 10000, "degenerate or discontinuous shape")
            chain.append(chain[-1] + length)
        visits = []
        if "edges" in leg:
            for i, (start, stop, way) in enumerate(leg["edges"]):
                require(
                    all(type(x) is int for x in (start, stop, way))
                    and len(visits) == start < stop <= end
                    and way > 0,
                    "non-contiguous edge visits",
                )
                visits.extend([(i, way)] * (stop - start))
            require(len(visits) == end, "partial trace")
        else:
            visits = [(i, None) for i in range(end)]
        steps, instructions = [], []
        expected = 0
        for i, m in enumerate(leg["maneuvers"]):
            a, b = m["begin_shape_index"], m["end_shape_index"]
            require(
                type(a) is int
                and type(b) is int
                and expected == a <= b <= end
                and (b > a or (a == end and i == len(leg["maneuvers"]) - 1)),
                "bad step sequence",
            )
            require(
                isinstance(m["instruction"], str)
                and m["instruction"]
                and number(m["length"])
                and m["length"] >= 0,
                "bad step",
            )
            steps.append(chain[a])
            instructions.append(m["instruction"])
            expected = b
        require(len(steps) >= 2 and steps[-1] == chain[-1], "missing terminal step")
        return cls(pts, tuple(chain), tuple(visits), tuple(steps), tuple(instructions))
