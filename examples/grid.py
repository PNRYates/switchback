"""Create a fictional 10 km street grid for exercising the native pipeline."""

import sys
from pathlib import Path

import osmium


def generate(path):
    size = 51

    def node(x, y):
        return 1 + y * size + x

    with osmium.SimpleWriter(str(path)) as writer:
        for y in range(size):
            for x in range(size):
                location = (
                    151.142130 + (x - 25) * 0.0022,
                    -33.744526 + (y - 25) * 0.0018,
                )
                writer.add_node(
                    osmium.osm.mutable.Node(id=node(x, y), location=location)
                )
        for i in range(size):
            for direction in (0, 1):
                ids = [node(i, j) if direction else node(j, i) for j in range(size)]
                tags = {"highway": "residential", "name": f"Grid {i}"}
                writer.add_way(
                    osmium.osm.mutable.Way(
                        id=1 + i * 2 + direction, nodes=ids, tags=tags
                    )
                )


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
