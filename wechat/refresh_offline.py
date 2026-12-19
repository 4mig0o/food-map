"""Refresh the full offline catalog using dish image references from a public Pages stores.json."""
import argparse
import json
import tempfile
from pathlib import Path

from export import HERE, encode, export
from build_map_covers import build


def refresh(public_manifest):
    public = json.loads(public_manifest.read_text("utf8"))["stores"]
    with tempfile.TemporaryDirectory() as tmp:
        index, details = export(Path(tmp) / "visitor", set(), {r["id"]: r for r in public})
    target = HERE / "app/sample/data.js"
    payload = encode({"index": index, "stores": details})
    temp = target.with_suffix(".tmp")
    temp.write_text("module.exports=" + payload, "utf8")
    temp.replace(target)
    build()
    print(f"{len(index)} stores; {sum('latitude' in r for r in index)} map locations")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("published_manifest", type=Path)
    refresh(parser.parse_args().published_manifest)
