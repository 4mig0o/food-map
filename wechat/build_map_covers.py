"""Pack small offline map thumbnails matched to the same video as each mapped store."""
import json
import re
from pathlib import Path

from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
IMAGES = ROOT / "assets/images"


def read(name):
    return json.loads((ROOT / "data" / name).read_text("utf8"))


def build(app=HERE / 'app', images=IMAGES, snapshot=None):
    dest = app / 'map-covers'
    bundle = (app / "sample/data.js").read_text("utf8").removeprefix("module.exports=")
    rows = json.loads(bundle)["index"]
    formal = {row["id"]: row for row in (read("restaurants.json") if snapshot is None else snapshot) if not row.get("addressOnly")}
    expansion = read("store-expansion-restaurants.json")["restaurants"] if snapshot is None else {}
    thumbnails = {}
    dest.mkdir(exist_ok=True)
    for row in rows:
        if "latitude" not in row:
            continue
        store_id = row["id"]
        if store_id in formal:
            photo = formal[store_id].get("coverImage")
            candidates = [(images.parent.parent / photo).resolve()] if photo else []
        else:
            videos = expansion.get(store_id, {}).get("videos", [])
            candidates = [images / "covers" / (video["id"] + ".jpg") for video in videos
                          if re.fullmatch(r"BV[0-9A-Za-z]+", video.get("id", ""))]
        source = next((p for p in candidates if p.resolve().is_relative_to(images) and p.is_file()), None)
        if source is None:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]+", store_id):
            raise ValueError("Unsafe store ID")
        with Image.open(source) as image:
            crop = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (104, 58),
                                method=Image.Resampling.LANCZOS)
            card = ImageOps.expand(crop, border=3, fill="white")
            card.save(dest / (store_id + ".jpg"), quality=50, optimize=True)
        thumbnails[store_id] = "/map-covers/" + store_id + ".jpg"
    (dest / "index.js").write_text("module.exports=" + json.dumps(thumbnails, separators=(",", ":")), "utf8")
    print(f"{len(thumbnails)} map covers")


if __name__ == "__main__":
    build()
