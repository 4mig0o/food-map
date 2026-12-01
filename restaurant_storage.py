"""Durable transactions for the published restaurant data and its companion files."""

import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

TRANSACTION = "data/.restaurant-transaction.json"
COMPANION_FILES = (
    "dish-review-history.json",
    "review-completion-intents.json",
    "dish-review-progress.json",
    "pending-videos.json",
    "store-expansion-restaurants.json",
)
WITHDRAWALS = "withdrawn-restaurant-videos.json"
TRANSACTION_FILES = ("restaurants.json", "confirmed-restaurants.json", WITHDRAWALS, *COMPANION_FILES)


def read_json(path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as handle:
            temporary = Path(handle.name)
            indent = 1 if path.name == "store-expansion-restaurants.json" else 2
            json.dump(data, handle, ensure_ascii=False, indent=indent)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def backup_file(root, path):
    path = Path(path)
    if not path.is_file():
        return None
    directory = root / "data/backups"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = directory / f"{path.stem}-{stamp}{path.suffix}"
    shutil.copy2(path, backup)
    return backup


@contextmanager
def write_session(root):
    """A server or an offline maintenance command owns the workspace writer."""
    lock_path = root / "data/.food-map-write.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as error:
            raise RuntimeError("Stop the Food Map server before running offline maintenance.") from error
        try:
            yield
        finally:
            handle.seek(0)
            release()


def video_ids(row):
    return [row["sourceVideoId"], *(visit["id"] for visit in row.get("repeatVisits", []))]


def withdrawn_ids(root):
    path = root / "data" / WITHDRAWALS
    if not path.exists():
        return set()
    values = read_json(path)
    if not isinstance(values, list) or any(not isinstance(v, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", v) for v in values):
        raise ValueError("Invalid formal-store withdrawal ledger")
    return set(values)


def compatibility_copy(rows):
    if not isinstance(rows, list):
        raise ValueError("restaurants.json must contain a list")
    by_video = {}
    for row in rows:
        video_id = row.get("sourceVideoId")
        if not isinstance(video_id, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", video_id):
            raise ValueError("Invalid published restaurant ID")
        if video_id in by_video:
            raise ValueError(f"Duplicate published restaurant {video_id}")
        by_video[video_id] = row
    return by_video


# Only point updates whose replay preserves the order and membership of the map
# use a compact journal. Structural edits keep the original full-document format.
PATCHABLE = {"restaurants.json", "confirmed-restaurants.json", "dish-review-history.json"}


def record_updates(name, previous, current):
    if name not in PATCHABLE:
        return None
    if name == "restaurants.json":
        if not isinstance(previous, list):
            return None
        before = compatibility_copy(previous)
        after = compatibility_copy(current)
        if list(before) != list(after):
            return None
    else:
        if not isinstance(previous, dict) or not isinstance(current, dict):
            return None
        before, after = previous, current
        if list(before) != list(after)[:len(before)]:
            return None
    return {key: value for key, value in after.items() if key not in before or before[key] != value}


def replay_updates(root, updates):
    if not isinstance(updates, dict) or not updates or set(updates) - PATCHABLE:
        raise RuntimeError("Invalid record update journal")
    documents = {}
    for name, patch in updates.items():
        if not isinstance(patch, dict) or not patch:
            raise RuntimeError("Invalid record updates")
        current = read_json(root / "data" / name)
        if name == "restaurants.json":
            records = compatibility_copy(current)
            if set(patch) - records.keys() or any(row.get("sourceVideoId") != key for key, row in patch.items()):
                raise RuntimeError("Published records do not match the journal")
            records.update(patch)
            documents[name] = list(records.values())
        else:
            if not isinstance(current, dict):
                raise RuntimeError("Missing record update base")
            current.update(patch)
            documents[name] = current
    return documents


def recover(root):
    """Replay the entire prepared transaction. Replaying after a second interruption is safe."""
    journal = root / TRANSACTION
    if not journal.exists():
        return False
    documents = read_json(journal)
    if isinstance(documents, dict) and set(documents) == {"recordUpdatesV1"}:
        documents = replay_updates(root, documents["recordUpdatesV1"])
    if (not isinstance(documents, dict) or not documents
            or set(documents).difference(TRANSACTION_FILES)):
        raise RuntimeError("Invalid restaurant transaction journal")
    for name, value in documents.items():
        write_json(root / "data" / name, value)
    journal.unlink()
    return True


def save_restaurants(root, rows, extras=None):
    """Call with the workspace writer reserved and from within the service data lock."""
    extras = dict(extras or {})
    if set(extras).difference(COMPANION_FILES):
        raise ValueError("Unsupported restaurant transaction companion file")
    recover(root)
    canonical = compatibility_copy(rows)
    previous_rows = read_json(root / "data/restaurants.json")
    previous_ids = {bv for row in previous_rows or [] for bv in video_ids(row)}
    current_ids = [bv for row in rows for bv in video_ids(row)]
    if len(current_ids) != len(set(current_ids)):
        raise ValueError("A video is linked to more than one published visit")
    withdrawn = withdrawn_ids(root)
    remaining = (withdrawn | previous_ids) - set(current_ids)
    if withdrawn != remaining:
        extras[WITHDRAWALS] = sorted(remaining)
    documents = {"restaurants.json": rows, "confirmed-restaurants.json": canonical, **extras}
    changes = {}
    updates = {}
    for name, value in documents.items():
        previous = previous_rows if name == "restaurants.json" else read_json(root / "data" / name)
        if previous != value:
            changes[name] = value
            patch = record_updates(name, previous, value)
            if patch:
                updates[name] = patch
    if changes:
        for name in changes:
            backup_file(root, root / "data" / name)
        journal = {"recordUpdatesV1": updates} if updates.keys() == changes.keys() else changes
        write_json(root / TRANSACTION, journal)
        # These are the same final documents that replay would reconstruct.
        for name, value in changes.items():
            write_json(root / "data" / name, value)
        (root / TRANSACTION).unlink()
    return tuple(changes)
