"""Build a graph once, then send requests as JSON on stdin."""

import argparse
import json
import sys

from .graph import build


def main():
    parser = argparse.ArgumentParser(prog="python -m switchback")
    commands = parser.add_subparsers(required=True, dest="command")
    setup = commands.add_parser("build", help="build from a recent NSW/ACT OSM extract")
    setup.add_argument("pbf")
    setup.add_argument(
        "--utc", required=True, help="source timestamp, e.g. 2026-12-18T21:21:19Z"
    )
    ride = commands.add_parser("ride", help="plan from stdin and write a new GPX")
    ride.add_argument("output")
    ride.add_argument("--evidence", action="store_true")
    args = parser.parse_args()
    if args.command == "build":
        build(args.pbf, args.utc)
        return
    from .bicycle import export

    result = export(sys.stdin, args.output, args.evidence)
    print(json.dumps(result, indent=2))
    return int("withheld" in result)


if __name__ == "__main__":
    sys.exit(main())
