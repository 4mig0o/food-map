"""Offline, verified data backups. Use restore --project for a data/ + assets/ tree.

The default light restore keeps the v1 flat data-directory API. Full restores
always produce a project tree. Never restore directly over a live project.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import overall_reviews
import restaurant_storage as storage


ROOT = Path(__file__).resolve().parent
# Frozen v1 schema. Do not derive it from the current transaction schema.
FILES = (
    "address-verifications.json", "confirmed-restaurants.json", "discovered-videos-extra.json",
    "discovered-videos.json", "dish-review-history.json", "dish-review-progress.json",
    "excluded-videos.json", "extra-address-verifications.json", "extra-dishes.json",
    "pending-videos.json", "restaurants.json", "review-completion-intents.json",
    "store-expansion-exclusions.json", "store-expansion-protected-records.json",
    "store-expansion-restaurants.json", "store-expansion-videos.json",
    "store-overall-reviews.json", "withdrawn-restaurant-videos.json",
)
V2_FILES = frozenset(FILES) | {"store-overall-review-readings.json"}
REQUIRED = {"restaurants.json", "confirmed-restaurants.json"}
SAMPLE = re.compile(r"review-samples/(BV[A-Za-z0-9]{10})-([a-f0-9]{16})\.json")
HEX = re.compile(r"[0-9a-f]{64}")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Duplicate manifest key {key}")
        result[key] = value
    return result


def _safe_source(root, name):
    # Called only with names from the schema or validated local image references.
    path = root
    for part in name.split("/"):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Linked recovery source: {path}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Recovery source outside project: {name}")
    return path


def _image_path(name, vid, evidence=False):
    prefix = "analysis-work/" if evidence else "assets/images/"
    if (not isinstance(name, str) or not name.startswith(prefix)
            or not re.fullmatch(r"[\w./-]+\.(jpg|jpeg|webp|png)", name, re.I)
            or any(not part or part.startswith(".") or part.endswith(".")
                   or re.match(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", part, re.I) for part in name.split("/"))):
        raise ValueError(f"Invalid image path: {name!r}")
    owner = re.match(r"(?:assets/images/(?:analysis|covers)|analysis-work)/(BV\w{10})(?:/|\.)", name)
    if owner and vid and owner[1] != vid:
        raise ValueError(f"Cross-video image for {vid}: {name}")
    return name


def _references(docs):
    """Recompute dependencies from source documents, never trust the ZIP's image list."""
    rows = docs["restaurants.json"]
    confirmed = docs["confirmed-restaurants.json"]
    if not isinstance(rows, list) or not isinstance(confirmed, dict):
        raise ValueError("Invalid restaurant documents")
    active = {row.get("sourceVideoId") for row in rows} | set(confirmed)
    progress = docs.get("dish-review-progress.json", {})
    required, historical, excluded = set(), {}, set()

    def record(row, vid, retired=False):
        def add(image):
            if image is None or image == "":
                return
            path = _image_path(image, vid)
            if retired:
                historical[path] = vid
            else:
                required.add(path)

        add(row.get("coverImage"))
        for dish in row.get("dishes", []):
            add(dish.get("image"))
            extra = dish.get("images") or []
            if not isinstance(extra, list):
                raise ValueError(f"Invalid image list for {vid}")
            for image in extra:
                add(image)
            for evidence in dish.get("priceCurrencyEvidence") or []:
                image = evidence.get("image") if isinstance(evidence, dict) else None
                if image:
                    if image.startswith("analysis-work/"):
                        excluded.add(_image_path(image, vid, evidence=True))
                    else:
                        add(image)

    for source in ("discovered-videos.json", "discovered-videos-extra.json",
                   "pending-videos.json", "store-expansion-videos.json"):
        videos = docs.get(source, [])
        if isinstance(videos, dict):
            videos = videos.get("videos", [])
        for video in videos.values() if isinstance(videos, dict) else videos:
            cover = video.get("cover")
            # Remote URLs are preserved verbatim; no network access during recovery.
            if cover and not cover.startswith(("https://", "http://", "//")):
                required.add(_image_path(cover, video.get("id")))
    for row in rows:
        record(row, row.get("sourceVideoId"))
    for vid, row in confirmed.items():
        record(row, vid)
    for vid, changes in docs.get("dish-review-history.json", {}).items():
        for row in changes:
            record(row, vid)

    revisions = {}
    for name, sample in docs.items():
        match = SAMPLE.fullmatch(name)
        if not match:
            continue
        vid, short = match.groups()
        row = sample["restaurant"]
        revision = _sha(json.dumps(sample, sort_keys=True, ensure_ascii=False).encode())
        if row.get("sourceVideoId") != vid or revision[:16] != short:
            raise ValueError(f"Invalid review snapshot: {name}")
        revisions[vid, short] = revision
        record(row, vid, retired=vid not in active and vid not in progress)

    def check(vid, state):
        key = state.get("snapshot")
        expected = revisions.get((vid, key))
        if not expected or state.get("revision") != expected:
            raise ValueError(f"Missing or inconsistent review snapshot: {vid}/{key}")

    for vid, state in progress.items():
        check(vid, state)
    for name, sample in docs.items():
        match = SAMPLE.fullmatch(name)
        if match and sample.get("before"):
            check(match[1], sample["before"])

    return required, historical, sorted(excluded)


def _metadata(docs, images):
    required, history, excluded = _references(docs)
    if set(images) != required | set(history):
        raise ValueError("Image list does not match all local references")
    missing = []
    for path, digest in sorted(images.items()):
        if digest is None and path not in required:
            missing.append({"videoId": history[path], "path": path})
        elif not isinstance(digest, str) or not HEX.fullmatch(digest):
            raise ValueError(f"Missing or invalid required image: {path}")
    return {"missingHistoricalImages": missing, "excludedAnalysisFrames": excluded,
            "snapshotCount": sum(bool(SAMPLE.fullmatch(k)) for k in docs)}


def _inspect(path, output=None, project=False):
    with ZipFile(path) as archive:
        names = [entry.orig_filename for entry in archive.infolist()]
        if (len(names) != len({s.casefold() for s in names}) or "manifest.json" not in names
                or any(entry.orig_filename != entry.filename or stat.S_ISLNK(entry.external_attr >> 16)
                       for entry in archive.infolist())):
            raise ValueError("Duplicate or unsafe archive member")
        manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=_unique)
        version, entries = manifest["format"], manifest["sha256"]
        fixed = set(FILES) if version == 1 else V2_FILES
        extra = set(entries) - fixed
        if (version not in (1, 2) or not fixed <= set(entries)
                or any(version == 1 or not SAMPLE.fullmatch(k) or not entries[k] for k in extra)):
            raise ValueError("Unknown recovery point format or file list")
        present = {name for name, sha in entries.items() if sha is not None}
        if not REQUIRED <= present:
            raise ValueError("Incomplete recovery point")
        docs = {}
        for name in sorted(present):
            data = archive.read(name)
            if _sha(data) != entries[name]:
                raise ValueError(f"Checksum mismatch: {name}")
            docs[name] = json.loads(data)

        packed = set()
        if version == 2:
            mode, images = manifest["mode"], manifest["images"]
            if mode not in ("light", "full"):
                raise ValueError("Unknown backup mode")
            for key, expected in _metadata(docs, images).items():
                if manifest[key] != expected:
                    raise ValueError(f"Inconsistent manifest: {key}")
            if mode == "full":
                packed = {name for name, digest in images.items() if digest}
                project = True
        if set(names) != present | packed | {"manifest.json"}:
            raise ValueError("Unexpected or missing archive member")
        for name in sorted(packed):
            data = archive.read(name)
            if _sha(data) != images[name]:
                raise ValueError(f"Image checksum mismatch: {name}")
            if output is not None:
                _write(output, name, data)
        if output is not None:
            for name in sorted(present):
                _write(output / "data" if project else output, name, archive.read(name))
    return manifest


def _write(folder, name, data):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(data)


def inspect_point(path, destination=None, *, project=False):
    try:
        if destination is not None:
            return restore(path, destination, project=project)
        return _inspect(path)
    except (BadZipFile, KeyError, TypeError, AttributeError) as err:
        raise ValueError(f"Invalid recovery point: {err}") from err


def create(root, directory, mode="light"):
    if mode not in ("light", "full"):
        raise ValueError("Use light or full")
    root, directory = Path(root).resolve(), Path(directory).resolve()
    if directory.is_relative_to(root):
        raise ValueError("Choose a backup directory outside the project")
    if not _safe_source(root, "data/restaurants.json").is_file():
        raise ValueError("Published data is missing")
    for name in ("data/.food-map-write.lock", "data/store-overall-reviews.lock"):
        _safe_source(root, name)
    directory.mkdir(parents=True, exist_ok=True)
    with storage.write_session(root), overall_reviews.write_lock(root):
        if (root / storage.TRANSACTION).exists():
            raise RuntimeError("Pending transaction: start the matching server to recover, then stop it")
        timestamp = datetime.now(timezone.utc)
        point = directory / f"food-map-{timestamp:%Y%m%dT%H%M%SZ}-{mode}-{uuid4().hex}.zip"
        try:
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                               stderr=subprocess.DEVNULL, text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            revision = None
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            staging = Path(scratch) / "snapshot.zip"
            docs, entries, images = {}, {}, {}
            samples = _safe_source(root, "data/review-samples")
            names = set(V2_FILES)
            for path in samples.glob("*.json"):
                name = "review-samples/" + path.name
                if not SAMPLE.fullmatch(name):
                    raise ValueError(f"Unexpected snapshot: {name}")
                names.add(name)
            with ZipFile(staging, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
                for name in sorted(names):
                    source = _safe_source(root, "data/" + name)
                    if not source.exists() and name in V2_FILES - REQUIRED:
                        entries[name] = None
                        continue
                    data = source.read_bytes()
                    docs[name] = json.loads(data)
                    archive.writestr(name, data)
                    entries[name] = _sha(data)
                required, historical, _ = _references(docs)
                for name in sorted(required | set(historical)):
                    source = _safe_source(root, name)
                    if not source.exists() and name not in required:
                        images[name] = None
                        continue
                    data = source.read_bytes()
                    if not data:
                        raise ValueError(f"Empty image: {name}")
                    images[name] = _sha(data)
                    if mode == "full":
                        archive.writestr(name, data, compress_type=ZIP_STORED)
                manifest = dict(format=2, mode=mode, createdAt=timestamp.isoformat(), gitHead=revision,
                                sha256=entries, images=images, **_metadata(docs, images))
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            inspect_point(staging)
            with staging.open("rb+") as stream:
                os.fsync(stream.fileno())
            staging.rename(point)
    return point


def restore(point, destination, *, project=False):
    """Validate and stage privately, publish only into an absent or empty directory."""
    destination = Path(destination).absolute()
    if (destination.is_symlink()
            or (destination.exists() and getattr(destination.lstat(), "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            or (destination.exists() and (not destination.is_dir() or any(destination.iterdir())))):
        raise FileExistsError("Restore requires a new or empty directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        staged = Path(scratch) / "restored"
        staged.mkdir()
        try:
            manifest = _inspect(point, staged, project)
        except (BadZipFile, KeyError, TypeError, AttributeError) as err:
            raise ValueError(f"Invalid recovery point: {err}") from err
        # Windows cannot atomically replace even an empty destination directory.
        empty = destination.exists()
        if empty:
            destination.rmdir()
        try:
            staged.rename(destination)
        except OSError:
            if empty:
                destination.mkdir(exist_ok=True)
            raise
    return manifest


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
        command = commands.add_parser(action)
        command.add_argument("directory", type=Path)
        if action == "create":
            command.add_argument("--mode", choices=["light", "full"], default="light")
    for action in ("verify", "restore"):
        command = commands.add_parser(action)
        command.add_argument("point", type=Path)
        if action == "restore":
            command.add_argument("destination", type=Path)
            command.add_argument("--project", action="store_true", help="Restore data/ layout (automatic for full)")
    args = parser.parse_args()
    if args.action == "create":
        print(create(ROOT, args.directory, args.mode))
    elif args.action == "plan":
        print(json.dumps(retention(args.directory), indent=2))
    elif args.action == "restore":
        restore(args.point, args.destination, project=args.project)
        print(args.destination)
    else:
        print(json.dumps(inspect_point(args.point), indent=2))


if __name__ == "__main__":
    main()
