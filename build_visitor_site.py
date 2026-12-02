"""Export only files needed by the public, read-only visitor site."""
import argparse
import json
import shutil
from pathlib import Path

from server import visitor_stores

ROOT = Path(__file__).resolve().parent
PAGE_FILES = (
    "index.html", "css/visitor.css", "js/visitor.js", "js/visitor-map.js",
    "js/price-review.js", "vendor/vue.js", "vendor/leaflet.js",
    "vendor/leaflet.css", "assets/images/sample-shaokao.svg",
)


def export(output):
    # Require a fresh artifact directory so old or private files cannot leak.
    output.mkdir(parents=True, exist_ok=False)
    stores = visitor_stores(ROOT)
    if not stores:
        raise ValueError("Visitor dataset is empty")
    files = set(PAGE_FILES)
    for store in stores:
        images = [store.get("coverImage"), *(d.get("image") for d in store["dishes"])]
        for image in filter(None, images):
            path = Path(image)
            source = (ROOT / path).resolve()
            if (not source.is_relative_to(ROOT / "assets" / "images")
                    or path.is_absolute() or ".." in path.parts
                    or path.suffix.lower() not in {".jpg", ".jpeg", ".webp", ".png"}):
                raise ValueError(f"Unsupported visitor image: {image}")
            files.add(image)
    for name in sorted(files):
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    page = output / "index.html"
    html = page.read_text("utf8")
    marker = '<html lang="zh-CN">'
    if html.count(marker) != 1:
        raise ValueError("Missing visitor HTML root")
    page.write_text(html.replace(marker, '<html lang="zh-CN" data-stores-url="./stores.json">'), "utf8")
    (output / "stores.json").write_text(json.dumps({"stores": stores}, ensure_ascii=False, separators=(",", ":"), allow_nan=False), "utf8")
    print(f"Exported {len(stores)} stores and {len(files)} visitor files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    export(parser.parse_args().output)
