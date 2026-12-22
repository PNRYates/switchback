"""Circuit geometry, search budgets and access checks."""

import io
import json
import tempfile
import unittest
from itertools import pairwise, repeat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from . import bike_loop, bike_source
from .bicycle import export, locations, metres, prove_candidate, validate_request
from .graph import Withheld
from .route import polyline
from .test_bicycle import pins


def loop(x, y, km):
    return {"origin": {"lon": x, "lat": y}, "targetKm": km}


# Public street junction used by the example.
PYMBLE = loop(151.142130, -33.744526, 20)


class LoopPolicy(unittest.TestCase):
    def test_strict_distance_request_before_worker(self):
        for km in (5, 12.5, 60):
            validate_request(dict(PYMBLE, targetKm=km))
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("switchback.bicycle.subprocess.run") as child,
        ):
            path = Path(directory) / "test.gpx"
            for body in (
                {},
                {"origin": PYMBLE["origin"], "minutes": 50},
                dict(PYMBLE, pace=15),
                dict(PYMBLE, origin=dict(PYMBLE["origin"], heading=12)),
                dict(PYMBLE, origin={"lon": 149, "lat": True}),
                loop(144.96, -37.81, 20),
                *(
                    dict(PYMBLE, targetKm=x)
                    for x in (
                        -3,
                        0,
                        4.999,
                        60.1,
                        "20",
                        True,
                        None,
                        float("nan"),
                        float("inf"),
                    )
                ),
            ):
                with self.subTest(request=body):
                    result = export(io.StringIO(json.dumps(body)), path)
                    self.assertIn("withheld", result)
                    self.assertFalse(path.exists())
            duplicate = json.dumps(PYMBLE)[:-1] + ', "targetKm":12}'
            self.assertIn("withheld", export(io.StringIO(duplicate), path))
            child.assert_not_called()

    def test_reject_out_and_back_repeated_lap_spur_bow_tie_and_wrong_length(self):
        a, b, c, d = (0, 0), (20000, 0), (20000, 20000), (0, 20000)
        square = [a, b, c, d, a]
        stats = bike_loop.shape_stats(square, 9000)
        self.assertGreater(stats["compactness"], 0.77)
        self.assertEqual(stats["repeatedMetres"], 0)
        for path in (
            square[:-1],
            [a, b, c, b, a],
            square + square[1:],
            [a, b, (24500, 0), b, c, d, a],
            [a, c, b, d, a],
        ):
            length = sum(metres(p, q) for p, q in pairwise(path))
            self.assertIsNone(bike_loop.shape_stats(path, length))
        self.assertIsNone(bike_loop.shape_stats(square, 10000))

    def test_ranking_uses_metres_not_vertex_counts(self):
        ride = {
            "points": [(0, 0), (100, 0), (200, 0), (300, 0), (3000, 0)],
            "visits": [
                {"first": 0, "last": 3, "highway": "cycleway"},
                {"first": 3, "last": 4, "highway": "primary_link"},
            ],
        }
        mix = bike_loop.road_mix(ride)
        self.assertGreater(mix["mainRoadMetres"], 8 * mix["cyclePathMetres"])
        self.assertEqual(mix["primaryOrTrunkMetres"], mix["mainRoadMetres"])
        base = dict(errorPct=0, compactness=0.5, repeatedMetres=0)
        for key, value in (
            ("errorPct", -6),
            ("compactness", 0.2),
            ("repeatedMetres", 20),
        ):
            self.assertGreater(
                bike_loop.score(base | {key: value}, 333), bike_loop.score(base, 333)
            )
        self.assertLess(
            bike_loop.score(base | {"cyclePathMetres": 300}, 333),
            bike_loop.score(base | mix, 333),
        )

    def test_matrix_spurs_move_only_the_two_generated_pins(self):
        def hint(*legs):
            return bike_loop.matrix_hint([{"shape": polyline(leg)} for leg in legs])

        o, start = (0, 0), (10, 0)
        a, b = (500, 0), (500, 500)
        x, y, z = (600, 0), (700, 0), (500, 600)
        # A common start/finish segment must stay, unlike the two excursions.
        self.assertEqual(
            hint([o, start, a, x, y], [y, x, a, b, z], [z, b, start, o]),
            ([o, start, a, b, start, o], (a, b)),
        )
        self.assertIsNone(hint([o, a], [x, b], [b, o]))  # disconnected hint
        self.assertIsNone(hint([o, a, x], [x, a], [a, o]))  # collapsed middle
        self.assertIsNone(bike_loop.matrix_hint([{}, {}, {}]))

    def test_hint_changes_search_pins_and_cost_but_never_supplies_a_route(self):
        origin = (151000000, -33700000)
        a, spur, b = (
            (151020000, -33700000),
            (151023000, -33700000),
            (151020000, -33680000),
        )
        matrix = [[{"distance": None} for _ in range(3)] for _ in range(3)]
        for i, pts in enumerate(([origin, a, spur], [spur, a, b], [b, origin])):
            matrix[i][(i + 1) % 3] = {
                "distance": sum(metres(p, q) for p, q in pairwise(pts)) / 1000,
                "shape": polyline(pts),
            }
        actor = Mock()
        actor.locate.return_value = [None, None]
        actor.matrix.return_value = {"sources_to_targets": matrix}
        start, x, y = pins((151, -33.7), (151.023, -33.7), (151.02, -33.68))
        with patch.object(bike_loop, "junction", side_effect=[x, y]):
            local, backup = bike_loop.proposals(actor, None, start, 7000)
        self.assertEqual([bike_loop.xy(p) for p in local.pins], [origin, a, b, origin])
        self.assertEqual(bike_loop.xy(backup.pins[1]), spur)
        actor.matrix.assert_called_once()
        self.assertEqual(actor.matrix.call_args.args[0]["shape_format"], "polyline6")
        actor.route.return_value = {"trip": {"summary": {"length": 1}}}
        with patch.dict(
            "sys.modules", {"valhalla": SimpleNamespace(ValhallaError=RuntimeError)}
        ):
            self.assertEqual(
                bike_loop.shortlist(actor, [local, backup], 7000, origin), []
            )
        self.assertEqual(
            [
                c.args[0]["costing_options"]["bicycle"]["use_roads"]
                for c in actor.route.call_args_list
            ],
            [0, 0.2],
        )

    def test_native_road_hint_reranks_before_the_source_scan(self):
        # Even with a geometry tie and no proof slots left, a later, less
        # exposed trace should get checked. A hint alone cannot release a ride.
        source = Mock(area=None)
        actor = Mock()
        option = bike_loop.Option([], [], [])
        ranked = [(0, option, i) for i in range(bike_loop.MAX_TRACES + 1)]

        def trace(actor, source, pins, i):
            kind = "residential" if i == bike_loop.MAX_TRACES - 1 else "trunk"
            edge = {"way_id": 1, "road_class": kind, "length": 5}
            return [([], [edge], [], 5000)], [0, 0]

        with (
            patch.dict(
                "sys.modules", {"valhalla": SimpleNamespace(ValhallaError=RuntimeError)}
            ),
            patch.object(bike_loop, "check_date"),
            patch.object(bike_loop, "resolve_origin", return_value=((0, 0), {1})),
            patch.object(bike_loop, "shortlist", return_value=ranked),
            patch.object(bike_loop, "trace_candidate", side_effect=trace) as walk,
            patch.object(
                bike_loop, "prove_candidate", side_effect=Withheld("blocked")
            ) as prove,
        ):
            result = bike_loop.plan_loop(actor, source, PYMBLE["origin"], 20)
        self.assertEqual(result, {"withheld": "noVerifiedLoop"})
        self.assertEqual(walk.call_count, bike_loop.MAX_TRACES)
        self.assertEqual(prove.call_count, bike_loop.BATCH)
        self.assertEqual(prove.call_args_list[0].args[1], bike_loop.MAX_TRACES - 1)
        source.load.assert_called_once_with({1})

    def test_heavy_or_inaccurate_incumbent_does_not_preempt_last_access_retry(self):
        self.check_retry("primary", 9)
        self.check_retry("residential", 9.6)  # ~8.9 km track is within 10% but not 5%

    def check_retry(self, highway, target):
        source = Mock(area=None)
        actor = Mock()
        points = [(0, 0), (20000, 0), (20000, 20000), (0, 20000), (0, 0)]
        length = sum(metres(a, b) for a, b in pairwise(points))
        edge = {"way_id": 1, "road_class": "residential", "length": length / 1000}
        legs = [(points, [edge], [], length)]
        option = bike_loop.Option([], [], [], low_roads=True)

        def shortlist(actor, options, target, point):
            return [(0, opt, len(opt.excluded)) for opt in options]

        def ride(highway):
            visit = {"first": 0, "last": 4, "highway": highway}
            return {"points": points, "metres": length, "visits": [visit]}, []

        with (
            patch.dict(
                "sys.modules", {"valhalla": SimpleNamespace(ValhallaError=RuntimeError)}
            ),
            patch.object(bike_loop, "check_date"),
            patch.object(bike_loop, "resolve_origin", return_value=((0, 0), {1})),
            patch.object(bike_loop, "proposals", return_value=[option, option]),
            patch.object(bike_loop, "shortlist", side_effect=shortlist),
            patch.object(bike_loop, "trace_candidate", return_value=(legs, [0, 0])),
            patch.object(
                bike_loop,
                "prove_candidate",
                side_effect=[
                    ride(highway),
                    ({}, [("a", [1])]),
                    ({}, [("b", [2])]),
                    ride("cycleway"),
                ],
            ),
        ):
            result = bike_loop.plan_loop(actor, source, PYMBLE["origin"], target)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["avoided"], ["a", "b"])
        self.assertEqual(result["loop"]["primaryOrTrunkMetres"], 0)
        self.assertEqual(source.load.call_count, 3)

    def test_origin_never_jumps_to_other_road(self):
        actor = Mock()
        pin = PYMBLE["origin"]
        edge = dict(
            correlated_lon=pin["lon"],
            correlated_lat=pin["lat"],
            inbound_reach=50,
            outbound_reach=50,
            percent_along=0.5,
            edge_info={"way_id": 1},
        )
        for edges, reason in (
            ([], "noCloseBicycleOrigin"),
            ([dict(edge, correlated_lat=pin["lat"] + 0.0002)], "noCloseBicycleOrigin"),
            ([edge, dict(edge, edge_info={"way_id": 2})], "ambiguousBicycleOrigin"),
            (
                [
                    dict(edge, inbound_reach=2),
                    dict(edge, correlated_lat=pin["lat"] + 0.00007),
                ],
                "disconnectedBicycleOrigin",
            ),
        ):
            actor.locate.return_value = [{"edges": edges}]
            with self.assertRaisesRegex(Withheld, reason):
                bike_loop.resolve_origin(actor, pin)

    def test_stale_map_rejected_before_search(self):
        actor = Mock()
        source = Mock()
        source.snapshot.utc = "2001-01-01T00:00:00Z"
        with (
            patch.dict(
                "sys.modules", {"valhalla": SimpleNamespace(ValhallaError=RuntimeError)}
            ),
            self.assertRaisesRegex(Withheld, "staleBikeSource"),
        ):
            bike_loop.plan_loop(actor, source, PYMBLE["origin"], 20)
        actor.locate.assert_not_called()
        source.load.assert_not_called()

    def test_distance_pruning_and_scan_bound(self):
        actor = Mock()
        actor.route.return_value = {"trip": {"summary": {"length": 1}}}
        stops = pins((151, -33.7), (151.01, -33.7))
        option = bike_loop.Option(locations(stops), [], [])
        source = Mock(area=None)
        with (
            patch.dict(
                "sys.modules", {"valhalla": SimpleNamespace(ValhallaError=RuntimeError)}
            ),
            patch.object(bike_loop, "check_date"),
            patch.object(bike_loop, "resolve_origin", return_value=((0, 0), {1})),
            patch.object(bike_loop, "proposals", return_value=repeat(option)),
        ):
            result = bike_loop.plan_loop(actor, source, PYMBLE["origin"], 20)
        self.assertEqual(result, {"withheld": "noVerifiedLoop"})
        self.assertEqual(actor.route.call_count, bike_loop.MAX_ROUTES)
        actor.trace_attributes.assert_not_called()
        source.load.assert_not_called()

    def test_coincident_different_nodes_do_not_close_and_foot_only_fails(self):
        source = bike_source.Source(
            None, snapshot=SimpleNamespace(key="fixture", utc="fixture")
        )
        source.turns = {}
        points = [(0, 0), (1000, 0), (500, 1000), (0, 0)]
        source.nodes = {i: (pt, {}) for i, pt in enumerate(points)}
        legs = []
        for i in range(3):
            source.ways[i + 1] = ({"highway": "cycleway"}, (i, i + 1))
            edge = dict(
                way_id=i + 1,
                id=i,
                forward=True,
                travel_mode="bicycle",
                use="cycleway",
                traversability="both",
                begin_shape_index=0,
                end_shape_index=1,
            )
            pts = points[i : i + 2]
            legs.append((pts, [edge], [edge], metres(*pts)))
        leg = {
            "summary": {"has_ferry": False, "has_time_restrictions": False},
            "maneuvers": [{"travel_mode": "bicycle"}],
        }
        trip = {"legs": [leg] * 3}
        with self.assertRaisesRegex(Withheld, "brokenReturn"):
            prove_candidate(source, trip, legs, [0], circuit=True)
        source.ways[3] = ({"highway": "footway"}, (2, 0))
        _, blocked = prove_candidate(source, trip, legs, [0], circuit=True)
        self.assertEqual(blocked[0][0]["reason"], "unconfirmedPath")
