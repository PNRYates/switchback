"""Read native edge IDs against the exact extract used to build the graph."""

from .graph import ROOT, Withheld, active, check_date, checked_actor

# Coarse NSW/ACT envelope. Actual coverage depends on the supplied PBF.
BOUNDS = (140.99, -37.76, 160.08, -28.13)


def check_coverage(stops, area=None, *, line=False):
    west, south, east, north = area or BOUNDS
    for p in stops:
        if not (west <= p["lon"] <= east and south <= p["lat"] <= north):
            raise Withheld("outsideCoverage")


def local_inputs(stops):
    check_coverage(stops)
    snapshot = active()
    check_date(utc=snapshot.utc)
    actor = checked_actor(snapshot)
    return actor, Source(ROOT / "map.osm.pbf", BOUNDS, snapshot=snapshot)


class Source:
    """Read only traversed IDs. Never write a per-user spatial index or cache."""

    def __init__(self, path, area=None, *, snapshot=None):
        self.path = path
        self.area = area
        self.snapshot = snapshot
        self.graph = snapshot.key[:16] if snapshot else None
        self.ways, self.nodes = {}, {}
        self.turns = None
        self.lookback = 1

    def load(self, ids):
        import osmium

        if self.turns is None:
            self.turns = {}
            for rel in osmium.FileProcessor(self.path, osmium.osm.RELATION).with_filter(
                osmium.filter.TagFilter(
                    ("type", "restriction"), ("type", "restriction:bicycle")
                )
            ):
                tags = dict(rel.tags)
                if "bicycle" in {s.strip() for s in tags.get("except", "").split(";")}:
                    continue
                rule = tags.get("restriction:bicycle", tags.get("restriction"))
                timed = tags.get(
                    "restriction:bicycle:conditional",
                    tags.get("restriction:conditional"),
                )
                if not (rule or timed):
                    continue  # e.g. only restriction:hgv
                via = tuple(
                    m.ref for m in rel.members if m.role == "via" and m.type == "w"
                )
                self.lookback = max(self.lookback, 1 + len(via))
                junctions = {
                    m.ref for m in rel.members if m.role == "via" and m.type == "n"
                }
                targets = {
                    m.ref for m in rel.members if m.role == "to" and m.type == "w"
                }
                for m in rel.members:
                    if m.role == "from" and m.type == "w":
                        self.turns.setdefault(m.ref, []).append(
                            (via, junctions, targets, rule, timed)
                        )
        missing = ids - self.ways.keys()
        if not missing:
            return
        nodes = set()
        for w in osmium.FileProcessor(self.path, osmium.osm.WAY).with_filter(
            osmium.filter.IdFilter(missing)
        ):
            refs = tuple(n.ref for n in w.nodes)
            self.ways[w.id] = dict(w.tags), refs
            nodes.update(refs)
        if missing - self.ways.keys():
            raise Withheld("missingWay")
        for n in osmium.FileProcessor(self.path, osmium.osm.NODE).with_filter(
            osmium.filter.IdFilter(nodes)
        ):
            self.nodes[n.id] = (n.location.x / 10, n.location.y / 10), dict(n.tags)
        if nodes - self.nodes.keys():
            raise Withheld("missingNodes")

    def restricted(self, history, target):
        """Also guard turns across breaks (a native break can reset turn state).

        History records (way, direction, exit node) for each contiguous run.
        A conditional restriction is never evaluated using the planning clock.
        """
        way, forward = target
        history = history[-self.lookback :]
        for i, (source, direction, node) in enumerate(history):
            for via, junctions, targets, rule, timed in self.turns.get(source, ()):
                if len(via) != len(history) - i - 1 or (
                    junctions and node not in junctions
                ):
                    continue
                if via and tuple(w for w, _, _ in history[i + 1 :]) != via:
                    continue
                if (
                    rule == "no_u_turn"
                    and source == way
                    and direction == forward
                    and not via
                ):
                    continue
                rules = [rule or "", timed or ""]
                if any(
                    ("only_" in r and way not in targets)
                    or ("no_" in r and way in targets)
                    or (r and "no_" not in r and "only_" not in r)
                    for r in rules
                ):
                    return True
        return False
