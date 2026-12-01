"""Offline recovery points for the map's published records and their JSON sources."""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import overall_reviews
import restaurant_storage as storage


ROOT = Path(__file__).resolve().parent
FILES = tuple(sorted(set(storage.TRANSACTION_FILES) | {
    "store-overall-reviews.json", "address-verifications.json", "extra-address-verifications.json",
    "discovered-videos.json", "discovered-videos-extra.json", "extra-dishes.json",
    "excluded-videos.json", "store-expansion-videos.json", "store-expansion-exclusions.json",
    "store-expansion-protected-records.json",
}))
REQUIRED = {"restaurants.json", "confirmed-restaurants.json"}


def inspect_point(path, destination=None):
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        entries = manifest["sha256"]
        if manifest["format"] != 1 or set(entries) != set(FILES):
            raise ValueError("Unknown recovery point format or file list")
        present = {name for name in FILES if entries[name] is not None}
        expected = sorted(present | {"manifest.json"})
        if not REQUIRED <= present or sorted(archive.namelist()) != expected:
            raise ValueError("Incomplete recovery point or unexpected archive member")
        for name in sorted(present):
            data = archive.read(name)
            if hashlib.sha256(data).hexdigest() != entries[name]:
                raise ValueError(f"Checksum mismatch: {name}")
            if destination is not None:
                (destination / name).write_bytes(data)
    return manifest


def create(root, directory):
    root, directory = root.resolve(), directory.resolve()
    if directory.is_relative_to(root):
        raise ValueError("Choose a backup directory outside the project")
    if not (root / "data/restaurants.json").is_file():
        raise ValueError("Published data is missing")
    directory.mkdir(parents=True, exist_ok=True)
    with storage.write_session(root), overall_reviews.write_lock(root):
        if (root / storage.TRANSACTION).exists():
            raise RuntimeError("Pending transaction: start the matching server to recover, then stop it")
        timestamp = datetime.now(timezone.utc)
        point = directory / f"food-map-{timestamp:%Y%m%dT%H%M%SZ}-{uuid4().hex}.zip"
        try:
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                               stderr=subprocess.DEVNULL, text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            revision = None
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            staging = Path(scratch) / "snapshot.zip"
            entries = {}
            with ZipFile(staging, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
                for name in FILES:
                    source = root / "data" / name
                    if not source.exists() and name not in REQUIRED:
                        entries[name] = None
                        continue
                    data = source.read_bytes()
                    json.loads(data)
                    archive.writestr(name, data)
                    entries[name] = hashlib.sha256(data).hexdigest()
                manifest = dict(format=1, createdAt=timestamp.isoformat(), gitHead=revision, sha256=entries)
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            inspect_point(staging)
            with staging.open("rb+") as stream:
                os.fsync(stream.fileno())
            staging.rename(point)
    return point


def restore(point, destination):
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError("Restore requires a new directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        staged = Path(scratch) / "data"
        staged.mkdir()
        inspect_point(point, staged)
        staged.rename(destination)


def retention(directory):
    if not directory.is_dir():
        raise FileNotFoundError(directory)
    points = []
    for path in directory.glob("food-map-*.zip"):
        manifest = inspect_point(path)
        stamp = datetime.fromisoformat(manifest["createdAt"]).astimezone(timezone.utc)
        points.append((stamp, path.name))
    points.sort(reverse=True)
    keep = {name for _, name in points[:3]}
    days = set()
    for stamp, name in points:
        if len(days) < 14 and stamp.date() not in days:
            days.add(stamp.date())
            keep.add(name)
    return {"keep": sorted(keep), "eligible": [name for _, name in points if name not in keep]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "plan"):
        commands.add_parser(action).add_argument("directory", type=Path)
    for action in ("verify", "restore"):
        command = commands.add_parser(action)
        command.add_argument("point", type=Path)
        if action == "restore":
            command.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.action == "create":
        print(create(ROOT, args.directory))
    elif args.action == "plan":
        print(json.dumps(retention(args.directory), indent=2))
    elif args.action == "restore":
        restore(args.point, args.destination)
        print(args.destination)
    else:
        print(json.dumps(inspect_point(args.point), indent=2))


if __name__ == "__main__":
    main()
