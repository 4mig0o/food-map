"""One visitor snapshot, separate local preview, Pages build and verified public WeChat bundle."""
import argparse
import ipaddress
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from build_visitor_site import ROOT, audit, check, encode, export, visitor_stores
from wechat.build_map_covers import build
from wechat.export import export as wx_export

PUBLIC = "https://4mig0o.github.io/food-map/"


def preview_root(value):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or url.username or url.password or url.query or url.fragment
            or not url.hostname or "\\" in value or ".." in url.path):
        raise ValueError("无效预览地址")
    if url.hostname != "localhost":
        host = ipaddress.ip_address(url.hostname)
        if not (host.is_loopback or host.is_private) or host.is_unspecified:
            raise ValueError("请使用本机或内网预览地址")
    return value.rstrip("/") + "/"


def public_proof(report, proof):
    if not proof or proof.get("snapshot") != report["snapshot"] or proof.get("images") != report["images"]:
        raise ValueError("请先核实线上 snapshot.json 与本版快照及图片摘要完全一致")


def verify(rows, index, details):
    if [item["id"] for item in index] != sorted(r["id"] for r in rows) or len(details) != len(rows):
        raise ValueError("门店 ID 不一致")
    for row in rows:
        store = details[row["id"]]
        for key in ("name", "city", "address", "dishes", "quotes", "quoteMeta"):
            if (store.get(key) or "") != (row.get(key) or ""):
                raise ValueError(f"{row['id']} {key} 不一致")
        if len(row.get("quoteMeta", [])) != len(row["quotes"]):
            raise ValueError(f"{row['id']} 缺少逐条评价来源")
        for axis in ("latitude", "longitude"):
            if store.get(axis) != row.get(axis):
                raise ValueError(f"{row['id']} {axis} 坐标不一致")


def offline(out, rows, assets, report, image_root):
    index, details = wx_export(out / "records", set(), {r["id"]: r for r in rows}, snapshot=rows)
    verify(rows, index, details)
    app = out / "wechat/app"
    shutil.copytree(ROOT / "wechat/app", app, ignore=shutil.ignore_patterns("sample", "map-covers", "config.js"))
    # Keep the owner's local WeChat project settings out of Git.
    project = ROOT / "wechat/project.config.json"
    if not project.is_file():
        project = ROOT / "wechat/project.example.json"
    shutil.copyfile(project, app.parent / "project.config.json")
    # In-tree builds otherwise inherit the website's ES module mode.
    for name in ("package.json", "test.cjs"):
        shutil.copyfile(ROOT / "wechat" / name, app.parent / name)
    (app / "config.js").write_bytes(b"module.exports=" + encode(
        dict(root="", env="", imageRoot=image_root, snapshot=report["snapshot"])))
    (app / "sample").mkdir()
    (app / "sample/data.js").write_bytes(b"module.exports=" + encode(dict(index=index, stores=details)))
    build(app, assets / "assets/images", rows)
    total = sum(p.stat().st_size for p in app.rglob("*") if p.is_file())
    if total > 2 * 1024 ** 2:
        raise ValueError(f"小程序离线目录超出本项目预算，共 {total} 字节")
    return dict(bytes=total, covers=len(list((app / "map-covers").glob("*.jpg"))),
                locations=sum("latitude" in r for r in index),
                photos=sum(bool(d["image"]) for s in details.values() for d in s["dishes"]))


def snapshot():
    rows = visitor_stores(ROOT)
    # Older visitor serializers lack quote metadata. Only recover it when the
    # same verified segments still render byte-for-byte identical text.
    if any(r["quotes"] and "quoteMeta" not in r for r in rows):
        import overall_reviews
        doc = overall_reviews.load_source(ROOT, readonly=True)
        readings = overall_reviews.review_readings(ROOT)
        formal = json.loads((ROOT / "data/restaurants.json").read_text("utf8"))
        by_id = {r["id"]: r.get("sourceVideoId") for r in formal}
        for row in rows:
            if "quoteMeta" in row or not row["quotes"]:
                continue
            bv = by_id[row["id"]]
            record = doc["records"][bv]
            parts = record["segments"]
            if record["status"] != "verified" or row["quotes"] != [
                    overall_reviews.segment_reading(part, readings.get(bv, {})) for part in parts]:
                raise ValueError(f"评价来源变化 {bv}")
            row["quoteMeta"] = [dict(startTime=p["startTime"], endTime=p["endTime"],
                                     method=record["verification"]["method"]) for p in parts]
    return rows


def run(args):
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    preview = args.mode == "preview"
    assets = args.assets.resolve() if args.assets else ROOT
    if not preview and (assets != ROOT or args.git_root.resolve() != ROOT):
        raise ValueError("正式构建必须使用当前 Git 项目及项目内图片")
    rows = snapshot()
    report = audit(rows, assets, args.git_root)
    report["mode"] = args.mode
    report["noPhoto"] = [[s["id"], d["name"]] for s in rows for d in s["dishes"] if not d["image"]]
    (out / "preflight.json").write_bytes(encode(report))
    check(report, not preview)
    if args.mode == "public":
        public_proof(report, json.loads(args.proof.read_text("utf8")) if args.proof else None)
    stage = out / "_building"
    export(stage / "site", snapshot=rows, report=report, assets=assets)
    # CI checks the mini program too, but only a proven public snapshot gets the live image URL.
    images = PUBLIC if args.mode == "public" else preview_root(args.image_root)
    bundle = offline(stage, rows, assets, report, images)
    (stage / "ready.json").write_bytes(encode(dict(mode=args.mode, snapshot=report["snapshot"], **bundle)))
    stage.rename(out / "ready")
    print(args.mode, report["snapshot"], bundle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["preview", "pages", "public"])
    parser.add_argument("output", type=Path, help="必须是新目录")
    parser.add_argument("--git-root", type=Path, default=ROOT)
    parser.add_argument("--assets", type=Path, help="隔离预览素材根目录，含 assets/images")
    parser.add_argument("--image-root", default="http://127.0.0.1:4175/")
    parser.add_argument("--proof", type=Path, help="从正式站点获取的 snapshot.json")
    run(parser.parse_args())
