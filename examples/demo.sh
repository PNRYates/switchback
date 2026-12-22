#!/usr/bin/env bash
# A synthetic network, never a real-world route.
set -eu
work=$(mktemp -d)
export SWITCHBACK_DATA="$work/graph"
python examples/grid.py "$work/grid.osm.pbf"
python -m switchback build "$work/grid.osm.pbf" --utc "$(date -u +%FT%TZ)"
python -m switchback ride "$work/grid.gpx" < examples/request.json
echo "Synthetic GPX saved in $work/grid.gpx"
