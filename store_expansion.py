"""Address-only catalog. Store links are derived from the store file on every read."""
from collections import Counter
from copy import deepcopy
import html
import json
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from analysis_jobs import timestamp
from restaurant_storage import video_ids, withdrawn_ids
from bilibili_client import VIDEO_ID

VIDEO_FILE = "data/store-expansion-videos.json"
STORE_FILE = "data/store-expansion-restaurants.json"
EXCLUSIONS_FILE = "data/store-expansion-exclusions.json"
EVIDENCE_DIR = "data/store-expansion-evidence"
PILOT_FILE = "work/store-expansion/pilot-review.json"
EVIDENCE_FIELDS = {"metadata", "comments", "lookups", "clues", "addressSubtitle"}
SOURCES = (
    "data/discovered-videos.json", "data/discovered-videos-extra.json",
    "data/recent-videos.json", "data/pending-videos.json",
    "work/_all-videos.json", "work/_space_videos_full.json",
)
LABELS = {
    "existing": "已关联现有店", "located": "新店已定位", "pending": "地址待核实",
    "multi": "多店待拆分", "conflict": "存在冲突", "excluded": "非探店",
    "unavailable": "视频不可访问", "failed": "处理失败",
    # 2026-11-13 新增：菜品已发布进正式地图。地址队列保留历史，但不再拦截该视频的发布/分析。
    "published": "已入图",
}
MULTI = re.compile(r"合集|一日[三多]餐|[+＋]|第一期|第二期|[一二三四五六七八九两]家(?:店|馆)|\d+家(?:店|馆)")
NON_VISIT = re.compile(r"^欢迎大家发邮箱投简历$|^精致中登的一天$")
OVERSEAS = {"曼谷", "清迈", "普吉", "新加坡", "东京", "大阪", "京都", "首尔", "釜山", "伦敦",
            "巴黎", "纽约", "吉隆坡", "槟城", "台北", "澳门", "香港", "罗马", "河内", "胡志明", "马尼拉", "雅加达"}


class ExpansionError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return deepcopy(default)


def load_videos(root):
    document = read(root / VIDEO_FILE, {"version": 1, "videos": {}, "inventory": {"status": "local"}})
    apply_expansion_exclusions(root, document)
    return document


def apply_expansion_exclusions(root, document):
    exclusions = read(root / EXCLUSIONS_FILE, {})
    exclusions = {**exclusions, **dict.fromkeys(withdrawn_ids(root), "正式门店已撤回")}
    for bv, reason in exclusions.items():
        if bv in document["videos"]:
            document["videos"][bv].update(status="excluded", reason=reason, expansionExcluded=True)


def get_video(root, bv, row=None):
    if not VIDEO_ID.fullmatch(bv):
        return None
    if row is None:
        row = load_videos(root)["videos"].get(bv)
    if not row:
        return None
    return {**row, **read(root / EVIDENCE_DIR / f"{bv}.json", {})}


def video_detail(root, bv):
    row = get_video(root, bv)
    if row:
        placements = placement_index(original_stores(root), load_stores(root)["restaurants"].values())
        apply_placement(row, placements)
    return row


def save_video_evidence(root, row, write):
    fields = {k: row.pop(k) for k in EVIDENCE_FIELDS if k in row}
    if fields:
        write(root / EVIDENCE_DIR / f"{row['id']}.json", fields)


def load_stores(root):
    return read(root / STORE_FILE, {"version": 1, "restaurants": {}})


def published_address(row):
    return row.get("status") == "published" and row.get("publicationKind") == "address-only"


def address_only_video_ids(root):
    """返回「只做地址收录、还不许发布菜品」的视频 ID 集合。

    仅发布门店地址的记录仍受保护。转入单店正式数据的记录沿用原流程。
    """
    linked = {link["id"] for row in load_stores(root)["restaurants"].values()
              if row["status"] == "located" or published_address(row) for link in row["videos"]}
    if linked:
        linked.difference_update(bv for row in original_stores(root) for bv in video_ids(row))
    return linked


def release_for_publish(*args, **kwargs):
    raise ExpansionError("请通过 /api/confirm 提交 fromExpansionId 与 expansionVersion。", 409)


def restore_released(*args, **kwargs):
    raise ExpansionError("请通过历史数据迁移工具复核悬挂地址记录。", 409)


def original_stores(root):
    return read(root / "data/restaurants.json", [])


def video_url(bv):
    return f"https://www.bilibili.com/video/{bv}/"


def safe_url(url):
    if not isinstance(url, str) or len(url) > 1800 or re.search(r"[\s\x00-\x1f]", url):
        return False
    try:
        p = urlsplit(url)
        return p.scheme == "https" and p.hostname and not p.username and not p.password and p.port in (443, None)
    except ValueError:
        return False


def clean(value, limit=500):
    return str(value or "").strip()[:limit]


def norm(value):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", value).casefold()).replace("_", "")


def split_title(title, aliases):
    body = re.split(r"\s*厨子.{0,5}探店", title, maxsplit=1)[0].strip()
    match = re.match(r"^([^·.。•：:]+)[·.。•：:](.+)$", body)
    city, shop = match.groups() if match else ("", body)
    city, shop = city.strip(), shop.strip()
    if city not in aliases and city not in OVERSEAS and city not in {"潮汕", "南雄"}:
        return "", body
    return city, shop


def merge_rows(document, rows, source, fetched_at, aliases):
    for item in rows:
        if not isinstance(item, dict):
            continue
        bv = next((item[k] for k in ("id", "bvid", "sourceVideoId")
                   if isinstance(item.get(k), str) and VIDEO_ID.fullmatch(item[k])), None)
        if not bv:
            continue
        title = clean(item.get("title") or item.get("videoTitle") or item.get("name"), 300)
        cover = clean(item.get("cover") or item.get("pic"), 600)
        if cover.startswith("//"):
            cover = "https:" + cover
        if cover.startswith("http://"):
            cover = "https://" + cover[7:]
        if not safe_url(cover) or not urlsplit(cover).hostname.endswith(".hdslb.com"):
            cover = ""
        record = document["videos"].setdefault(bv, {
            "id": bv, "url": video_url(bv), "status": "pending", "sources": {},
        })
        record["sources"][source] = fetched_at
        # Data from the author's upload listing takes precedence over local queue labels.
        if title and (source.startswith(("work/", "bilibili/")) or not record.get("title")):
            record["title"] = html.unescape(title)
        if cover and not record.get("cover"):
            record["cover"] = cover
        published = item.get("publishedAt") or item.get("created")
        if isinstance(published, int):
            record["publishedAt"] = published
        aid = item.get("aid")
        if isinstance(aid, int) and aid > 0:
            record["aid"] = str(aid)
        city, name = split_title(record.get("title", ""), aliases)
        record.update(city=city, titleName=name)
        if "checkedAt" not in record:
            title_text = record.get("title", "")
            if NON_VISIT.fullmatch(title_text):
                record.update(status="excluded", reason="标题明确为招聘或日常内容")
            elif MULTI.search(title_text) or re.search(r"合集", record.get("legacyExclusion", "")):
                record.update(status="multi", reason="可能涉及多家店，需逐家确认")
            elif record.get("status") != "excluded":
                record.update(status="pending", reason="已纳入投稿清单，待查具体门店")


def regions(root):
    return read(root / "data/regions.json", {}).get("aliases", {})


def merge_local(root, document):
    aliases = regions(root)
    for source in SOURCES:
        path = root / source
        data = read(path, None)
        if data is None:
            continue
        date = data.get("fetchedAt") or data.get("updatedAt") if isinstance(data, dict) else None
        if not date:
            from datetime import datetime, timezone
            date = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        rows = data.get("videos", data) if isinstance(data, dict) else data
        merge_rows(document, rows.values() if isinstance(rows, dict) else rows, source, date, aliases)
    for row in read(root / "data/excluded-videos.json", []):
        bv = row.get("id")
        if bv not in document["videos"]:
            merge_rows(document, [row], "data/excluded-videos.json", None, aliases)
        if bv in document["videos"]:
            document["videos"][bv]["legacyExclusion"] = clean(row.get("reason"))
    merge_rows(document, original_stores(root), "data/restaurants.json", None, aliases)
    apply_expansion_exclusions(root, document)
    return document


def checked_address(value):
    # An explicit premises, street, numbered unit or village group, not a city name.
    return bool(re.search(r"\d+[A-Za-z]?\s*(?:号|號|楼|樓|室|铺|舖|栋|棟|层|层|座|门|門)|"
                          r"\d+\s*[A-Za-z][A-Za-z .'-]{3,}|[路街巷道].{0,18}(?:交[叉汇]处|路口)|"
                          r"(?:村|街道|园区).{0,26}(?:门面|旁|对面|号|组|組|市场|市場)|"
                          r"(?:大[厦廈]|酒店|市场|市場|中心|广场|廣場).{0,10}(?:内|內|地下|[BFL]\d|[一二三四五]楼|[一二三四五]樓)",
                          value, re.I))


def evidence(value, label):
    if not isinstance(value, dict):
        raise ExpansionError(f"请填写{label}依据")
    excerpt, url = clean(value.get("excerpt"), 1200), value.get("url")
    if not excerpt or not safe_url(url):
        raise ExpansionError(f"{label}依据需要原文和可访问的 HTTPS 来源")
    return {"excerpt": excerpt, "url": url, "checkedAt": clean(value.get("checkedAt"), 55) or timestamp()}


def validate_store(body, videos):
    result = {key: clean(body.get(key), limit) for key, limit in (
        ("name", 160), ("province", 45), ("city", 70), ("address", 480), ("note", 600), ("locationStatus", 25))}
    if not all(result[key] for key in ("name", "province", "city", "address")):
        raise ExpansionError("请填写店名、省份或地区、城市和具体地址")
    administrative = {norm(result[k]) for k in ("city", "province")}
    administrative |= {part + suffix for part in tuple(administrative) for suffix in ("市", "省", "区", "縣", "县")}
    if norm(result["address"]) in administrative or (
            not checked_address(result["address"]) and body.get("specificAddress") is not True):
        raise ExpansionError("请提供可定位到门店或建筑的地址")
    result["specificAddress"] = body.get("specificAddress") is True
    if result["locationStatus"] not in {"", "current", "filmed", "closed", "relocated"}:
        raise ExpansionError("地址状态无效")
    point = body.get("coordinates")
    if not isinstance(point, dict):
        raise ExpansionError("请填写坐标")
    lon, lat, system = point.get("longitude"), point.get("latitude"), point.get("system")
    if any(type(v) not in (int, float) for v in (lon, lat)) or not -180 <= lon <= 180 or not -90 <= lat <= 90:
        raise ExpansionError("经纬度超出有效范围")
    if (lon, lat) == (0, 0) or system not in {"GCJ-02", "WGS84", "BD-09"}:
        raise ExpansionError("请提供已知坐标系的有效坐标")
    precision = point.get("precision")
    if precision not in {"shop", "building"} or not safe_url(point.get("url")):
        raise ExpansionError("请提供门店或建筑点位及坐标来源链接")
    result["coordinates"] = {"longitude": lon, "latitude": lat, "system": system,
                             "precision": precision, "url": point["url"]}
    result["addressEvidence"] = evidence(body.get("addressEvidence"), "地址")
    # The source must identify an actual place, rather than just a results page.
    source = urlsplit(result["addressEvidence"]["url"])
    if source.path.rstrip("/") in {"/search", "/s", "/maps/search"} or "/search/" in source.path:
        raise ExpansionError("请提供商户或建筑详情页，搜索入口不能单独作为依据")
    links = body.get("videos")
    if not isinstance(links, list) or not 1 <= len(links) <= 150:
        raise ExpansionError("至少关联一个视频及该视频的门店依据")
    result["videos"] = []
    for link in links:
        if not isinstance(link, dict) or not isinstance(link.get("id"), str) or link["id"] not in videos:
            raise ExpansionError("关联视频不在本轮投稿清单")
        if videos[link["id"]].get("expansionExcluded"):
            raise ExpansionError("该视频已从地址扩充中移除", 409)
        proof = evidence(link.get("identity"), "视频对应门店")
        if urlsplit(proof["url"]).hostname not in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"} or link["id"] not in urlsplit(proof["url"]).path:
            raise ExpansionError("视频对应依据必须可跳回同一 BV")
        if not any(row["id"] == link["id"] for row in result["videos"]):
            result["videos"].append({"id": link["id"], "identity": proof})
    return result


def base_name(name):
    return norm(re.sub(r"\s*[（(][^()（）]+[）)]\s*$", "", name))


def same_formal_branch(first, second):
    """Require matching locality, full branch name and address before linking two visits."""
    for key in ("province", "city", "name", "address"):
        a, b = (unicodedata.normalize("NFKC", str(row.get(key) or "")).strip().casefold()
                for row in (first, second))
        if not a or a != b:
            return False
    return True


def same_store(first, second):
    return base_name(first["name"]) == base_name(second["name"]) and norm(first["address"]) == norm(second["address"])


def is_multi_video(row):
    return (row.get("status") == "multi" or row.get("multiUnresolved") is True
            or "合集" in str(row.get("title") or ""))


def save_store(root, store_id, body, write, backup):
    doc = load_stores(root)
    rows = doc["restaurants"]
    existing = rows.get(store_id)
    expected = body.get("version")
    if (existing and (type(expected) is not int or expected != existing["version"])) or (not existing and expected is not None):
        raise ExpansionError("记录已更新，请刷新后再修改", 409)
    if store_id != "new" and not existing:
        raise ExpansionError("找不到该门店", 404)
    action = body.get("action", "save")
    if action == "publish-address":
        if existing and published_address(existing):
            return existing
        if not existing or existing["status"] != "located":
            raise ExpansionError("仅可发布已核实地址的门店。", 409)
        videos = load_videos(root)["videos"]
        validate_store(existing, videos)
        if any(is_multi_video(videos[link["id"]]) for link in existing["videos"]):
            raise ExpansionError("合集或多店视频不发布地址。", 409)
        if any(same_store(row, existing) for row in original_stores(root)):
            raise ExpansionError("该地址已有正式地图门店，请关联原点位", 409)
        history = list(existing.get("history", []))
        history.append({k: v for k, v in existing.items() if k != "history"})
        record = dict(existing, status="published", publicationKind="address-only",
                      publishedAt=timestamp(), history=history[-20:])
    elif action == "withdraw" and existing and (existing["status"] != "published" or published_address(existing)):
        record = dict(existing, status="withdrawn")
    elif action in {"save", "restore"}:
        if existing and existing["status"] == "published":
            raise ExpansionError("请先撤回已发布地址，或在正式店铺流程中编辑。", 409)
        new_fields = body.get("restaurant") if action == "save" else existing
        if not isinstance(new_fields, dict):
            raise ExpansionError("请填写门店信息")
        videos = load_videos(root)["videos"]
        fields = validate_store(new_fields, videos)
        single = {link["id"] for link in fields["videos"] if videos[link["id"]].get("status") != "multi"}
        if any(key != store_id and row.get("status") in {"located", "published"} and
               any(link.get("id") in single for link in row.get("videos", []))
               for key, row in rows.items()):
            raise ExpansionError("此单店视频已关联其他扩充门店，请打开原记录。", 409)
        if any(same_store(row, fields) for row in original_stores(root)):
            raise ExpansionError("该地址已有正式地图门店，请关联原点位", 409)
        if any(key != store_id and same_store(row, fields) for key, row in rows.items()):
            raise ExpansionError("该门店已存在，请打开原记录增加视频来源", 409)
        history = list((existing or {}).get("history", []))
        if existing:
            history.append({k: v for k, v in existing.items() if k != "history"})
        record = dict(fields, status="located", history=history[-20:])
    else:
        raise ExpansionError("操作无效")
    store_id = uuid4().hex if store_id == "new" else store_id
    record.update(id=store_id, version=(existing["version"] + 1 if existing else 1), updatedAt=timestamp())
    rows[store_id] = record
    backup(root / STORE_FILE)
    write(root / STORE_FILE, doc)
    return record


def point_on_map(row):
    point = row["coordinates"]
    lat, lon = point["latitude"], point["longitude"]
    if point["system"] == "BD-09":
        x, y = lon - .0065, lat - .006
        factor = math.pi * 3000 / 180
        r = math.hypot(x, y) - .00002 * math.sin(y * factor)
        theta = math.atan2(y, x) - .000003 * math.cos(x * factor)
        lon, lat = r * math.cos(theta), r * math.sin(theta)
    elif (point["system"] == "WGS84" and row["province"] not in {"海外", "香港", "澳门", "台湾"}
          and 72 <= lon <= 138 and 0 < lat < 56):
        x, y = lon - 105, lat - 35
        dlat = -100 + 2*x + 3*y + .2*y*y + .1*x*y + .2*math.sqrt(abs(x))
        dlon = 300 + x + 2*y + .1*x*x + .1*x*y + .1*math.sqrt(abs(x))
        common = (20*math.sin(6*x*math.pi)+20*math.sin(2*x*math.pi))*2/3
        dlat += common + (20*math.sin(y*math.pi)+40*math.sin(y*math.pi/3))*2/3 + (160*math.sin(y*math.pi/12)+320*math.sin(y*math.pi/30))*2/3
        dlon += common + (20*math.sin(x*math.pi)+40*math.sin(x*math.pi/3))*2/3 + (150*math.sin(x*math.pi/12)+300*math.sin(x*math.pi/30))*2/3
        rad = math.radians(lat)
        magic = 1 - .006693421622965943 * math.sin(rad)**2
        lat += dlat*180/(6335552.717000426/magic**1.5*math.pi)
        lon += dlon*180/(6378245/math.sqrt(magic)*math.cos(rad)*math.pi)
    if point["system"] == "WGS84" and (row["province"] in {"海外", "香港", "澳门", "台湾"}
                                       or not (72 <= lon <= 138 and 0 < lat < 56)):
        route = "https://www.google.com/maps/dir/?" + urlencode({"api": 1, "destination": f"{lat},{lon}"})
    else:
        route = "https://uri.amap.com/navigation?" + urlencode({"to": f"{lon:.7f},{lat:.7f},{row['name']}", "coordinate": "gaode"})
    return {"latitude": lat, "longitude": lon, "routeUrl": route}


def placement_index(original, stores):
    placed = {bv: [row["id"]] for row in original for bv in video_ids(row)}
    linked = {}
    published_links = {}
    for row in stores:
        if row["status"] == "located" or published_address(row):
            target = published_links if published_address(row) else linked
            for link in row["videos"]:
                target.setdefault(link["id"], []).append(row["id"])
    return placed, linked, published_links


def apply_placement(row, placements):
    bv = row["id"]
    placed, linked, published_links = placements
    row["processingStatus"] = row["status"]
    if row.get("expansionExcluded") and bv not in placed:
        row["label"] = LABELS[row["status"]]
        return
    if bv in placed or row.get("existingStoreId"):
        row.update(status="existing", storeIds=placed.get(bv) or [row["existingStoreId"]])
    if bv in linked or bv in published_links:
        row["storeIds"] = list(dict.fromkeys([*row.get("storeIds", []),
                                              *linked.get(bv, []), *published_links.get(bv, [])]))
        if not row.get("multiUnresolved"):
            row["status"] = ("located" if bv in linked else
                             "existing" if bv in placed or row.get("existingStoreId") else "published")
    row["label"] = LABELS[row["status"]]


def snapshot(root, job=None, details=False):
    doc = load_videos(root)
    original = original_stores(root)
    stores = list(load_stores(root)["restaurants"].values())
    placements = placement_index(original, stores)
    _, linked, _ = placements
    for row in stores:
        if row["status"] == "located" or published_address(row):
            row.update(point_on_map(row))
        for link in row["videos"]:
            link["title"] = doc["videos"].get(link["id"], {}).get("title", link["id"])
            link["url"] = video_url(link["id"])
    videos = []
    for item in sorted(doc["videos"].values(), key=lambda x: x.get("publishedAt", 0), reverse=True):
        bv = item["id"]
        row = get_video(root, bv, item) if details else dict(item)
        apply_placement(row, placements)
        if not details:
            row = {k: v for k, v in row.items() if k not in (EVIDENCE_FIELDS | {"sources"})}
        videos.append(row)
    revisit_ids = {v["id"] for store in original for v in store.get("repeatVisits", [])}
    counts = Counter(row["status"] for row in videos)
    pilot = read(root / PILOT_FILE, {})
    return {"videos": videos, "restaurants": stores, "inventory": {
                **{k: v for k, v in doc["inventory"].items() if k != "pages"},
                "pilotReviewed": bool(pilot.get("verifiedAt")),
            }, "job": job, "addressProvider": doc.get("addressProvider"),
            "counts": {**{key: counts[key] for key in LABELS}, "videos": len(videos),
                       "original": len(original), "newStores": sum(r["status"] == "located" for r in stores),
                       "publishedAddressStores": sum(published_address(r) for r in stores),
                       "linkedVideos": len(linked), "repeatVisits": sum(bool(r.get("existingStoreId")) or r["id"] in revisit_ids for r in videos) +
                       sum(len(r["videos"]) - 1 for r in stores if r["status"] == "located"),
                       "multiLinked": sum(len(r.get("storeIds", [])) > 1 for r in videos),
                       "titleChecked": sum("title" in row.get("finishedPhases", []) for row in videos),
                       "cluesChecked": sum("clues" in row.get("finishedPhases", []) for row in videos),
                       "unresolved": sum(counts[k] for k in ("pending", "multi", "conflict", "unavailable", "failed"))}}

