from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent
items = json.loads((ROOT / "data" / "title-store-queries.json").read_text(encoding="utf-8"))
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (FoodMap address verification)"})

def unesc(value: str) -> str:
    value = html.unescape(value)
    try:
        return json.loads('"' + value.replace('"', '\\"') + '"')
    except Exception:
        return value.encode("utf-8").decode("unicode_escape") if "\\u" in value else value

def field(obj: str, name: str) -> str:
    m = re.search(r'"' + re.escape(name) + r'":"((?:\\.|[^"\\])*)"', obj)
    return unesc(m.group(1)) if m else ""

out = {}
for item in items:
    query = f"{item['city']} {item['name']}"
    url = "https://www.so.com/s?q=" + quote(query)
    try:
        response = session.get(url, timeout=30)
        response.encoding = "utf-8"
        text = response.text
    except Exception as exc:
        out[item["id"]] = {"query": query, "error": str(exc)}
        continue
    text = html.unescape(text)
    # 360's onebox embeds a JSON list with the POI coordinates and metadata.
    list_match = re.search(r'var list = (\[[\s\S]*?\]);var mapOptions', text)
    try:
        records = json.loads(list_match.group(1)) if list_match else []
    except json.JSONDecodeError:
        records = []
    chosen = None
    for record in records:
        name = record.get("name") or record.get("name_wipe") or ""
        if name and any(token in name for token in [item["name"], item.get("alias", "")]):
            chosen = record
            break
    # A generic title such as “包子” or “鸡饭” often returns an unrelated POI.
    # Never silently use the first result unless its name contains the title
    # (or an explicitly supplied alias).
    if chosen is None:
        for record in records:
            candidate_name = record.get("name") or record.get("name_wipe") or ""
            if item["name"] in candidate_name or (item.get("alias") and item["alias"] in candidate_name):
                chosen = record
                break
    if chosen:
        out[item["id"]] = {
            "query": query,
            "name": chosen.get("name") or chosen.get("name_wipe") or "",
            "address": chosen.get("address") or "",
            "province": chosen.get("province") or "",
            "city": chosen.get("city") or "",
            "area": chosen.get("area") or "",
            "latitude": chosen.get("y"),
            "longitude": chosen.get("x"),
            "pguid": chosen.get("pguid") or "",
            "source": url,
        }
    else:
        out[item["id"]] = {"query": query, "source": url, "error": "no 360 map POI"}
    time.sleep(0.4)

(ROOT / "data" / "360-addresses.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
