"""Access policy, route contracts and export failure tests."""

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from .bicycle import (
    candidate,
    export,
    gpx,
    locations,
    prove,
    road_mix,
    traced_leg,
)
from .bike_access import Blocked, access, native_access, permission, span
from .bike_source import Source
from .graph import Withheld
from .route import polyline


def pins(*pairs):
    return [{"lon": lon, "lat": lat} for lon, lat in pairs]


# Public road/path junctions, not private GPS. Native geometry is never frozen.
HYDE = pins((151.2123516, -33.8735471), (151.2100941, -33.8731999))


class RoadSections(unittest.TestCase):
    def test_group_adjacent_names_only_and_preserve_all_totals(self):
        pts = [(x * 1000, 0) for x in (0, 1, 2, 3, 4, 5, 4, 3)]
        visits = [
            dict(
                first=i,
                last=i + 1,
                way=i,
                leg=1,
                highway="primary",
                roadName="North Rd",
            )
            for i in range(len(pts) - 1)
        ]
        visits[2] = dict(first=2, last=3, highway="cycleway")
        visits[6]["leg"] = 2
        ride = dict(points=pts, visits=visits)
        roads = road_mix(ride, details=True)
        self.assertEqual(
            [s["metres"] for s in roads["highlights"]], [222, 222, 111, 111]
        )
        self.assertEqual([s["fromM"] for s in roads["highlights"]], [0, 334, 556, 667])
        self.assertEqual(roads["otherStretches"], 0)
        for key, value in road_mix(ride).items():
            self.assertEqual(roads[key], value)

    def test_unnamed_ways_and_late_major_link(self):
        points = [(i * 1000, 0) for i in range(10)]
        visits = [
            dict(first=i, last=i + 1, way=i, leg=1, highway="tertiary")
            for i in range(9)
        ]
        visits[-1].update(highway="trunk_link", roadName="A1")
        roads = road_mix(dict(points=points, visits=visits), details=True)
        self.assertEqual(roads["otherStretches"], 3)
        self.assertEqual(len(roads["highlights"]), 6)
        self.assertIsNone(roads["highlights"][0]["name"])
        self.assertEqual(roads["highlights"][-1]["name"], "A1")
        self.assertAlmostEqual(roads["primaryOrTrunkMetres"], 111.2, delta=0.1)
        self.assertAlmostEqual(roads["mainRoadMetres"], 1000.8, delta=0.2)


class Access(unittest.TestCase):
    def test_ambiguous_paths_and_restrictions(self):
        for hw in ("path", "footway", "pedestrian", "track", "bridleway"):
            with (
                self.subTest(highway=hw),
                self.assertRaisesRegex(Blocked, "unconfirmedPath"),
            ):
                permission({"highway": hw, "foot": "designated", "lcn": "yes"}, True)
            self.assertEqual(
                permission({"highway": hw, "bicycle": "designated"}, True),
                "bicycle=designated",
            )
        for extra in (
            {"highway": "steps", "bicycle": "yes"},
            {"highway": "motorway"},
            {"highway": "construction"},
            {"highway": "elevator"},
            {"highway": "cycleway", "area": "yes"},
            {"bicycle": "no"},
            {"bicycle": "dismount"},
            {"bicycle": "use_sidepath"},
            {"bicycle": "permissive"},
            {"bicycle": "yes;dismount"},
            {"vehicle": "customers"},
            {"access": "private", "bicycle": "yes"},
            {"access": "destination"},
            {"bicycle:conditional": "yes @ (Mo-Fr)"},
            {"access:conditional": "no @ (wet)"},
            {"vehicle:backward:conditional": "no @ (sunset-sunrise)"},
            {"opening_hours": "Mo-Fr"},
            {"oneway:bicycle:conditional": "no @ (Sa-Su)"},
            {"surface": "sand"},
            {"motorroad": "yes"},
        ):
            with self.subTest(tags=extra), self.assertRaises(Blocked):
                permission({"highway": "cycleway"} | extra, True)

    def test_direction_and_bicycle_exemptions(self):
        road = {"highway": "residential"}
        for fields, forward in [
            ({"oneway": "yes"}, False),
            ({"oneway": "-1"}, True),
            ({"oneway:bicycle": "yes"}, False),
            ({"oneway": "alternating"}, True),
            ({"junction": "roundabout"}, False),
            ({"bicycle:backward": "no"}, False),
            ({"access:forward": "private"}, True),
            ({"vehicle:backward": "no"}, False),
        ]:
            with self.subTest(fields=fields), self.assertRaises(Blocked):
                permission(road | fields, forward)
        self.assertEqual(permission(road | {"oneway": "-1"}, False), "road")
        self.assertEqual(
            permission(road | {"oneway": "yes", "oneway:bicycle": "no"}, False), "road"
        )
        self.assertEqual(
            permission({"highway": "path", "bicycle:backward": "yes"}, False),
            "bicycle=yes",
        )
        with self.assertRaises(Blocked):
            permission({"highway": "path", "bicycle:backward": "yes"}, True)

    def test_barrier_and_native_warnings(self):
        for extra in (
            {"barrier": "gate"},
            {"barrier": "cycle_barrier"},
            {"barrier": "stile"},
            {"barrier": "kerb", "kerb": "raised"},
            {"locked": "yes"},
            {"bicycle": "dismount"},
            {"access:conditional": "no @ (wet)"},
        ):
            with self.subTest(node=extra), self.assertRaises(Blocked):
                access(extra, True)
        access({"barrier": "kerb", "kerb": "flush"}, False)
        edge = {"travel_mode": "bicycle", "traversability": "both", "use": "cycleway"}
        for extra in (
            {"travel_mode": "pedestrian"},
            {"use": "escalator"},
            {"use": "ferry"},
            {"use": "steps"},
            {"traversability": "backward"},
            {"has_time_restrictions": True},
            {"dismount": True},
        ):
            with self.subTest(edge=extra), self.assertRaises(Blocked):
                native_access(edge | extra)

    def test_exact_directed_run_no_shortcut_or_parallel_guess(self):
        nodes = {i: ((i * 100, 0), {}) for i in range(4)}
        refs = tuple(nodes)
        run, begin, end = span(
            [(150, 0), (200, 0), (270, 0)], refs, nodes, True, True, True
        )
        self.assertEqual((run, begin, end), ((1, 2, 3), {1, 2}, {2, 3}))
        self.assertEqual(
            span([(200, 0), (100, 0)], refs, nodes, False, False, False)[0], (2, 1)
        )
        for points in [
            [(0, 0), (200, 0)],
            [(170, 0), (150, 0)],
            [(100, 5), (200, 5)],
            [(100, 0), (150, 0), (200, 0)],
        ]:
            with self.subTest(points=points), self.assertRaises(Blocked):
                span(points, refs, nodes, True, True, True)
        with self.assertRaises(Blocked):
            span([(100, 0), (200, 0)], refs + refs, nodes, True, False, False)

    def test_only_traversed_nodes_and_contiguous_junctions(self):
        source = Source(None)
        source.turns = {}
        source.ways = {1: ({"highway": "cycleway"}, (1, 2, 3, 4))}
        source.nodes = {i: ((i * 100, 0), {}) for i in range(1, 5)}
        source.nodes[3][1]["barrier"] = "gate"
        edge = {
            "way_id": 1,
            "forward": True,
            "travel_mode": "bicycle",
            "use": "cycleway",
            "traversability": "both",
        }
        history = []
        prove(source, history, edge, [(100, 0), (200, 0)], True, False)
        with self.assertRaisesRegex(Blocked, "barrier"):
            prove(source, history, edge, [(200, 0), (300, 0), (400, 0)], False, True)
        with self.assertRaisesRegex(Blocked, "brokenNodeChain"):
            prove(source, history, edge, [(100, 0), (200, 0)], False, True)
        source.nodes[3][1].clear()
        source.turns = {1: [((), {2}, {1}, None, "no_straight_on @ (Mo-Fr)")]}
        with self.assertRaisesRegex(Blocked, "restrictedTurn"):
            prove(source, history, edge, [(200, 0), (300, 0)], False, True)
        source.lookback = 2
        source.turns = {1: [((8,), set(), {9}, "only_right_turn", None)]}
        self.assertTrue(source.restricted([(1, True, 2), (8, True, 3)], (10, True)))
        self.assertFalse(source.restricted([(1, True, 2), (8, True, 3)], (9, True)))


class Contract(unittest.TestCase):
    def setUp(self):
        self.pts = [(151200000, -33870000), (151200100, -33870000)]
        self.shape = polyline(self.pts)
        self.leg = {
            "shape": self.shape,
            "summary": {
                "length": 0.009,
                "has_time_restrictions": False,
                "has_ferry": False,
            },
            "maneuvers": [
                {
                    "begin_shape_index": i,
                    "end_shape_index": 1,
                    "length": 0.009 if i == 0 else 0,
                    "instruction": "Ride" if i == 0 else "Arrive",
                    "travel_mode": "bicycle",
                }
                for i in (0, 1)
            ],
        }
        self.edge = {
            "id": 4,
            "way_id": 8,
            "begin_shape_index": 0,
            "end_shape_index": 1,
            "forward": True,
            "travel_mode": "bicycle",
            "use": "cycleway",
            "traversability": "both",
        }
        self.actor = Mock()
        self.actor.trace_attributes.return_value = {
            "shape": self.shape,
            "edges": [self.edge],
        }
        self.pins = locations(pins((151.2, -33.87), (151.2001, -33.87)))
        self.trip = {
            "locations": [dict(p, original_index=i) for i, p in enumerate(self.pins)],
            "units": "kilometers",
            "legs": [self.leg],
        }
        self.actor.route.return_value = {"trip": self.trip}
        self.source = Mock(
            area=None,
            ways={8: ({"highway": "cycleway"}, (1, 2))},
            nodes={i + 1: (pt, {}) for i, pt in enumerate(self.pts)},
        )

    def test_road_label_is_map_data_only(self):
        tags = self.source.ways[8][0]
        tags.update(highway="primary", ref="A1")
        for raw, expected in [
            ("", "A1"),
            ("West Road", "West Road"),
            ("Bad\nlabel", None),
        ]:
            tags["name"] = raw
            ride, rejected = candidate(self.actor, self.source, self.pins, [])
            self.assertFalse(rejected)
            self.assertEqual(ride["visits"][0].get("roadName"), expected)
            if expected:
                self.assertNotIn(expected.encode(), gpx(ride))

    def test_true_costing_shape_and_coverage(self):
        ride, rejected = candidate(self.actor, self.source, self.pins, [])
        self.assertFalse(rejected)
        self.assertEqual(ride["points"], self.pts)
        self.assertEqual(self.actor.route.call_args.args[0]["costing"], "bicycle")
        trace = self.actor.trace_attributes.call_args.args[0]
        self.assertEqual(
            (trace["costing"], trace["shape_match"]), ("bicycle", "edge_walk")
        )
        self.actor.trace_attributes.return_value["shape"] = polyline(
            [self.pts[0], (151200101, -33870000)]
        )
        with self.assertRaisesRegex(Withheld, "differentShape"):
            traced_leg(self.actor, self.leg)
        self.actor.trace_attributes.return_value["shape"] = self.shape
        self.edge["begin_shape_index"] = 1
        with self.assertRaises(ValueError):
            traced_leg(self.actor, self.leg)

    def test_incorrect_length_time_mode_and_stop_order(self):
        self.leg["summary"]["length"] = 0.03
        with self.assertRaises(ValueError):
            traced_leg(self.actor, self.leg)
        self.leg["summary"]["length"] = 0.009
        self.leg["summary"]["has_time_restrictions"] = True
        with self.assertRaisesRegex(Withheld, "nonCyclingOrTimedLeg"):
            candidate(self.actor, self.source, self.pins, [])
        self.leg["summary"]["has_time_restrictions"] = False
        self.leg["maneuvers"][0]["travel_mode"] = "pedestrian"
        with self.assertRaisesRegex(Withheld, "nonCyclingOrTimedLeg"):
            candidate(self.actor, self.source, self.pins, [])
        self.trip["locations"].reverse()
        with self.assertRaises(ValueError):
            candidate(self.actor, self.source, self.pins, [])

    def test_no_synthetic_join_or_far_snap(self):
        self.pins.append(dict(self.pins[-1], name="3"))
        self.trip["locations"].append(dict(self.pins[-1], original_index=2))
        self.trip["legs"].append(self.leg)
        with self.assertRaisesRegex(Withheld, "brokenStop"):
            candidate(self.actor, self.source, self.pins, [])
        self.pins[1]["lon"] = self.trip["locations"][1]["lon"] = 151.21
        with self.assertRaisesRegex(Withheld, "stopTooFar"):
            candidate(self.actor, self.source, self.pins, [])

    def test_invalid_stops_or_failed_worker_do_not_create_or_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ride.gpx"
            with patch("switchback.bicycle.subprocess.run") as child:
                for bad in (
                    "[]",
                    "[{}]",
                    "[" * 17000,
                    '[{"lon":151,"lon":151,"lat":-33.7},{"lon":151,"lat":-33.71}]',
                    json.dumps([dict(HYDE[0], costing="auto"), HYDE[1]]),
                    json.dumps([dict(HYDE[0], lon=True), HYDE[1]]),
                    json.dumps([HYDE[0], {"lon": 144.96, "lat": -37.81}]),
                ):
                    self.assertIn("withheld", export(io.StringIO(bad), path))
                child.assert_not_called()
                child.side_effect = subprocess.TimeoutExpired("native", 1)
                self.assertEqual(
                    export(io.StringIO(json.dumps(HYDE)), path), {"withheld": "timeout"}
                )
                self.assertFalse(path.exists())
                path.write_bytes(b"previous")
                self.assertIn("withheld", export(io.StringIO(json.dumps(HYDE)), path))
                self.assertEqual(path.read_bytes(), b"previous")
