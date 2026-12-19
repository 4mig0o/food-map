"""Export the visitor site and audit its complete set of local images."""
import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from PIL import Image
from server import visitor_stores as server_stores

ROOT = Path(__file__).resolve().parent
PAGE_FILES = (
    "index.html", "css/visitor.css", "js/visitor.js", "js/visitor-map.js",
    "js/price-review.js", "vendor/vue.js", "vendor/leaflet.js",
    "vendor/leaflet.css", "assets/images/sample-shaokao.svg",
)
READINGS = "data/store-overall-review-readings.json"


def export_coordinates(store):
    # Map projection math can differ by one ULP across platforms. Nine decimal
    # places preserve sub-millimetre precision without changing the source row.
    row = dict(store)
    for key in ("latitude", "longitude"):
        if type(row.get(key)) is float:
            row[key] = round(row[key], 9)
    return row


def visitor_stores(root):
    return [export_coordinates(row) for row in server_stores(root)]


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def asset_path(root, name):
    path = Path(name)
    source = (root / path).resolve()
    if (not name.startswith("assets/images/") or name != path.as_posix()
            or not source.is_relative_to(root / "assets/images")
            or ".." in path.parts or "\\" in name or ":" in name
            or path.suffix.lower() not in {".jpg", ".jpeg", ".webp", ".png"}):
        raise ValueError(f"Unsupported visitor image: {name}")
    return source


def asset_refs(stores):
    refs = {}
    for store in stores:
        for image in (store.get("coverImage"), *(d.get("image") for d in store["dishes"])):
            if image:
                refs.setdefault(image, set()).add(store["id"])
    return refs


def git_index(repo):
    raw = subprocess.check_output(["git", "--no-optional-locks", "-C", str(repo),
                                   "ls-files", "--stage", "-z", "--", "assets/images", READINGS])
    index = {}
    for entry in raw.decode("utf8").split("\0"):
        if entry:
            metadata, name = entry.split("\t", 1)
            mode, oid, stage = metadata.split()
            if stage == "0" and mode.startswith("100"):
                index[name] = oid
    return index


def same_readings(local, indexed):
    # Git for Windows may convert line endings differently on checkout and staging.
    return local.replace(b"\r\n", b"\n") == indexed.replace(b"\r\n", b"\n")


def audit(stores, assets, repo=None):
    if not stores or len({s["id"] for s in stores}) != len(stores):
        raise ValueError("Empty visitor snapshot or duplicate store ID")
    refs = asset_refs(stores)
    legacy = set(json.loads((ROOT / "wechat/legacy-images.json").read_text("utf8"))) - refs.keys()
    index = git_index(repo) if repo else {}
    # A tracked but unstaged reading copy would render differently on Pages.
    readings_match = False
    if READINGS in index and (ROOT / READINGS).is_file():
        indexed = subprocess.check_output(["git", "-C", str(repo), "cat-file", "blob", index[READINGS]])
        readings_match = same_readings((ROOT / READINGS).read_bytes(), indexed)
    hashes, missing, invalid, untracked, changed = {}, [], [], [], []
    for name in sorted(refs.keys() | legacy):
        path = asset_path(assets, name)
        if repo and name not in index:
            untracked.append(name)
        if not path.is_file():
            missing.append(name)
            continue
        data = path.read_bytes()
        hashes[name] = sha(data)
        if name in index:
            blob = b"blob %d\0" % len(data) + data
            if hashlib.new("sha1" if len(index[name]) == 40 else "sha256", blob).hexdigest() != index[name]:
                changed.append(name)
        try:
            with Image.open(path) as img:
                img.load()
        except (OSError, ValueError, Image.DecompressionBombError):
            invalid.append(name)
    issues = sorted(set(missing + invalid + changed + untracked))
    return dict(snapshot=sha(encode(stores)), stores=len(stores),
                dishes=sum(len(s["dishes"]) for s in stores),
                quotes=sum(len(s["quotes"]) for s in stores),
                images=hashes, legacy=sorted(legacy), missing=missing, invalid=invalid,
                untracked=untracked, changed=changed, gitChecked=bool(repo),
                readingsTracked=READINGS in index, readingsMatch=readings_match,
                affected={name: sorted(refs.get(name, [])) for name in issues})


def check(report, strict):
    if report["missing"] or report["invalid"]:
        raise ValueError(f"缺图 {len(report['missing'])}，损坏 {len(report['invalid'])}，构建中止")
    if strict and (not report["gitChecked"] or report["untracked"] or report["changed"]
                   or not report["readingsTracked"] or not report.get("readingsMatch")):
        raise ValueError(f"未跟踪图片 {len(report['untracked'])}，Git 内容不同 {len(report['changed'])}，"
                         f"阅读稿受跟踪 {report['readingsTracked']}、与 Git 一致 {report.get('readingsMatch', False)}，禁止发布")


def export(output, *, snapshot=None, report=None, assets=ROOT):
    stores = visitor_stores(ROOT) if snapshot is None else snapshot
    if report is None:
        report = audit(stores, assets)
    check(report, False)
    if report["snapshot"] != sha(encode(stores)):
        raise ValueError("Snapshot changed after preflight")
    output.mkdir(parents=True, exist_ok=False)
    for name in sorted(set(PAGE_FILES) | report["images"].keys()):
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name in report["images"]:
            shutil.copyfile(asset_path(assets, name), dest)
            if sha(dest.read_bytes()) != report["images"][name]:
                raise ValueError(f"Image changed during export: {name}")
        else:
            shutil.copyfile((assets if name.startswith("assets/") else ROOT) / name, dest)
    page = output / "index.html"
    html = page.read_text("utf8")
    marker = '<html lang="zh-CN">'
    if html.count(marker) != 1:
        raise ValueError("Missing visitor HTML root")
    page.write_text(html.replace(marker, '<html lang="zh-CN" data-stores-url="./stores.json">'), "utf8")
    (output / "stores.json").write_bytes(encode({"stores": stores}))
    (output / "snapshot.json").write_bytes(encode({"snapshot": report["snapshot"], "images": report["images"]}))
    print(f"Exported {len(stores)} stores and {len(report['images'])} images")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--require-tracked", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    rows = visitor_stores(ROOT)
    result = audit(rows, ROOT, ROOT if args.require_tracked else None)
    if args.report:
        args.report.write_bytes(encode(result))
    check(result, args.require_tracked)
    export(args.output, snapshot=rows, report=result)
