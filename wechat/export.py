"""Build a visitor-only WeChat dataset. Run from any working directory."""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from server import visitor_stores


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def export(destination, approved, public_stores=None, *, snapshot=None):
    if destination.exists():
        raise ValueError("请选择新的空目标路径，避免混用两个版本")
    rows = sorted(visitor_stores(ROOT) if snapshot is None else snapshot, key=lambda row: row["id"])
    if len({s["id"] for s in rows}) != len(rows) or len(rows) < 12:
        raise ValueError("门店清单不完整或 ID 重复")
    formal = json.loads((ROOT / "data/restaurants.json").read_text("utf8"))
    systems = {r["id"]: r.get("coordinateSystem") for r in formal}
    destination.mkdir(parents=True)
    (destination / "stores").mkdir()
    index, details, media = [], {}, {}

    def image(asset):
        if not asset or asset not in approved:
            return ""
        if asset in media:
            return media[asset]
        path = (ROOT / asset).resolve()
        if not path.is_relative_to(ROOT / "assets/images") or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("无效公开图片路径")
        from PIL import Image, ImageOps
        from io import BytesIO
        with Image.open(path) as original:
            picture = ImageOps.exif_transpose(original).convert("RGB")
            picture.thumbnail((960, 960))
            stream = BytesIO()
            picture.save(stream, "JPEG", quality=78, optimize=True)
        data = stream.getvalue()
        name = "media/" + hashlib.sha256(data).hexdigest() + ".jpg"
        (destination / "media").mkdir(exist_ok=True)
        (destination / name).write_bytes(data)
        media[asset] = name
        return name

    for row in rows:
        sid = row["id"]
        if not re.fullmatch(r"[\w-]+", sid):
            raise ValueError(f"不支持的门店 ID {sid}")
        fields = {key: row.get(key) or "" for key in ("id", "name", "city", "address", "cuisine")}
        fields["addressOnly"] = bool(row.get("addressOnly"))
        # visitor_stores has already projected these coordinates. Unknown source systems
        # may fall back to unprojected numbers and must never be used for navigation.
        lat, lon = row.get("latitude"), row.get("longitude")
        known = str(systems.get(sid)).lower().replace("-", "") in {"gcj02","bd09","wgs84"}
        precision = row.get("coordinatePrecision")
        fields["precision"] = "approximate"
        if ((known or fields["addressOnly"]) and precision in {"shop","building"}
                and not row.get("approximateLocation")
                and all(type(n) in (float,int) and math.isfinite(n) for n in (lat,lon))
                and abs(lat)<=90 and abs(lon)<=180 and (lat,lon)!=(0,0)):
            # Outside mainland China require explicit GCJ-02, otherwise keep address only.
            if row.get("province") not in {"香港","澳门","台湾","海外"} or str(systems.get(sid)).lower().replace("-","") == "gcj02":
                fields.update(latitude=lat, longitude=lon, precision=precision)
        if "latitude" not in fields and all(type(n) in (float, int) and math.isfinite(n)
                                             for n in (lat, lon)) and abs(lat) <= 90 and abs(lon) <= 180 and (lat, lon) != (0, 0):
            fields.update(latitude=lat, longitude=lon, precision="approximate")
        dishes = [{**dish, "image": image(dish.get("image"))} for dish in row["dishes"]]
        if public_stores is not None:
            public = public_stores.get(sid, {})
            published = {(d["name"], d.get("variant"), d.get("image")) for d in public.get("dishes", [])}
            for dish, original in zip(dishes, row["dishes"]):
                asset = original.get("image")
                if (original["name"], original.get("variant"), asset) in published and asset and asset.startswith("assets/images/"):
                    dish["image"] = asset
        index.append({**fields, "dishNames": [d["name"] for d in dishes]})
        details[sid] = {**fields, "dishes": dishes, "cover": image(row.get("coverImage")), "quotes": row["quotes"]}
        if "quoteMeta" in row:
            if len(row["quoteMeta"]) != len(row["quotes"]):
                raise ValueError(f"评价来源和内容数量不一致 {sid}")
            details[sid]["quoteMeta"] = row["quoteMeta"]
        (destination / "stores" / (sid+".json")).write_text(encode(details[sid]), "utf8")
    (destination / "index.json").write_text(encode(index), "utf8")
    return index, details


def sample(index, details, dest, source):
    # Include address-only, multi-currency, map and photo paths before filling by city.
    chosen = {}
    for predicate in [lambda r:r["addressOnly"], lambda r:r["city"]=="香港",
                      lambda r:bool(details[r["id"]]["dishes"]), lambda r:"latitude" in r]:
        for r in index:
            if predicate(r):
                chosen[r["id"]] = r
                break
    for r in sorted(index, key=lambda r:(r["city"],r["name"])):
        if len(chosen)==12:
            break
        if r["city"] not in {s["city"] for s in chosen.values()}:
            chosen[r["id"]] = r
    for r in index:
        if len(chosen)==12:
            break
        chosen[r["id"]] = r
    import shutil
    payload = {sid:details[sid].copy() for sid in chosen}
    dest.mkdir(parents=True, exist_ok=False)
    for row in payload.values():
        for obj, field in [(row,"cover"), *((d,"image") for d in row["dishes"])]:
            if obj[field]:
                asset = obj[field]
                (dest / "media").mkdir(exist_ok=True)
                shutil.copyfile(source / asset, dest / asset)
                obj[field] = "/sample/" + asset
    (dest / "data.js").write_text("module.exports="+encode({"index":list(chosen.values()),"stores":payload}), "utf8")
    if sum(p.stat().st_size for p in dest.rglob("*") if p.is_file()) > 1500000:
        raise ValueError("体验素材超过预算，请缩减授权图片后重新生成")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--approved-images", type=Path, help="已获授权的 assets/images 路径 JSON 数组")
    args = parser.parse_args()
    approved = json.loads(args.approved_images.read_text("utf8")) if args.approved_images else []
    if not isinstance(approved,list) or not all(isinstance(i,str) for i in approved):
        parser.error("授权清单须为路径数组")
    index, details = export(args.output, set(approved))
    if args.sample:
        sample(index, details, args.sample, args.output)
    print(f"已导出 {len(index)} 家，地图浏览点位 {sum('latitude' in r for r in index)} 个")
