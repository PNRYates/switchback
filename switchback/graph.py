"""Local Valhalla build and integrity checks for one NSW/ACT extract."""

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryFile

ROOT = Path(os.environ.get("SWITCHBACK_DATA", "map")).resolve()


class Withheld(Exception):
    """No GPX can be issued for this request."""


def check_date(*, utc):
    age = datetime.now(UTC) - datetime.fromisoformat(utc)
    if not timedelta(0) <= age <= timedelta(days=30):
        raise Withheld("staleBikeSource")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Snapshot:
    utc: str
    source: str
    tiles: str

    @property
    def key(self):
        return hashlib.sha256(
            f"{self.utc}:{self.source}:{self.tiles}".encode()
        ).hexdigest()


def active():
    return Snapshot(**json.loads((ROOT / "manifest.json").read_text()))


def _inventory(tiles):
    # Reject extra or substituted tiles from a different build.
    lines = []
    for path in sorted(tiles.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlink in graph")
        if path.is_dir():
            continue
        if not path.is_file() or path.suffix != ".gph":
            raise ValueError("unexpected graph file")
        with path.open("rb") as fp:
            digest = hashlib.file_digest(fp, "sha256").hexdigest()
        lines.append(f"{digest}  tiles/{path.relative_to(tiles)}\n")
    return "".join(lines).encode()


def _actor_for_checked_path(path):
    import valhalla

    config = valhalla.get_config("", str(path))
    config["mjolnir"].update(max_cache_size=64000000, concurrency=1)
    # pyvalhalla 3.9.3 leaks a named file per dict configuration. Use an
    # anonymous file on the Linux VM so even killing a stuck reader is safe.
    with TemporaryFile(mode="w+") as fp:
        json.dump(config, fp)
        fp.flush()
        return valhalla.Actor(f"/proc/self/fd/{fp.fileno()}")


def tile_digest():
    inventory = _inventory(ROOT / "tiles")
    if not inventory:
        raise Withheld("emptyGraph")
    return hashlib.sha256(inventory).hexdigest()


def build(pbf, utc):
    import valhalla

    check_date(utc=utc)
    ROOT.mkdir(parents=True, exist_ok=False)
    source = ROOT / "map.osm.pbf"
    shutil.copyfile(pbf, source)
    tiles = ROOT / "tiles"
    tiles.mkdir()
    config = valhalla.get_config("", str(tiles))
    config["mjolnir"].update(admin=str(ROOT / "admins.sqlite"), concurrency=1)
    settings = ROOT / "config.json"
    settings.write_text(json.dumps(config))
    tools = Path(valhalla.__file__).parent / "bin"
    for tool, flags in [("admins", []), ("tiles", ["-j", "1"])]:
        subprocess.run(
            [tools / f"valhalla_build_{tool}", "-c", settings, *flags, source],
            cwd=ROOT,
            check=True,
        )
    snapshot = Snapshot(utc, digest(source), tile_digest())
    (ROOT / "manifest.json").write_text(json.dumps(vars(snapshot), indent=2))


def checked_actor(snapshot):
    if (
        digest(ROOT / "map.osm.pbf") != snapshot.source
        or tile_digest() != snapshot.tiles
    ):
        raise Withheld("mapChanged")
    return _actor_for_checked_path(ROOT / "tiles")
