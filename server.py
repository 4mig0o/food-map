import json
import hashlib
import math
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from analysis_jobs import AnalysisJobManager
import overall_reviews
import restaurant_storage
import store_expansion
import store_expansion_runner
from bilibili_client import BilibiliError, VIDEO_ID, auth_status as check_bilibili_auth_status, fetch_recent_videos, get_cookie

try:
    from video_analyzer import analyze_video as analyze_video_media
    from video_analyzer import dish_dedup_key, dish_variant
    from video_analyzer import title_fields as region_title_fields
except ImportError:
    analyze_video_media = None
    dish_dedup_key = None
    dish_variant = None
    region_title_fields = None

ROOT = Path(__file__).resolve().parent
DATA_LOCK = threading.RLock()
JOB_MANAGERS = {}
EXPANSION_MANAGERS = {}
EXPANSION_ACTIVE = {"queued", "running", "cancelling"}
APP_VERSION = "food-map-analysis-20261218-62"
# 菜品价格允许的币种（2026-11-20 用户要求新增泰铢、澳门币、其他）。
#   CNY 人民币 / HKD 港币 / THB 泰铢 / MOP 澳门币 / OTHER 其他
PRICE_CURRENCIES = (None, "CNY", "HKD", "THB", "MOP", "KRW", "OTHER")
# 报价旁证里的币种：在上面基础上允许内部标记 RMB / UNKNOWN / unconfirmed-local
OBSERVATION_CURRENCIES = {"CNY", "HKD", "THB", "MOP", "KRW", "OTHER",
                          "RMB", "UNKNOWN", "unconfirmed-local"}
# 一道菜除了主图之外，最多还能挂几张附加画面（抽屉里可翻看）。
MAX_DISH_IMAGES = 6
ANALYSIS_CAPABILITIES_LOCK = threading.Lock()
ANALYSIS_CAPABILITIES_CACHE = {"checkedAt": 0.0, "root": "", "value": None}
ANALYSIS_CAPABILITIES_TTL = 15
AUTH_STATUS_CACHE = {"checkedAt": 0.0, "cookieKey": "", "value": None}

CITY_PROVINCE = {
    "济宁": "山东", "许昌": "河南", "北京": "北京", "三亚": "海南", "玉林": "广西", "曼谷": "海外",
    "湛江": "广东", "香港": "香港", "沈阳": "辽宁", "晋城": "山西", "新乡": "河南", "漳州": "福建",
    "毕节": "贵州", "泰州": "江苏", "清远": "广东", "博白": "广西", "海口": "海南", "广州": "广东",
    "上海": "上海", "天津": "天津", "顺德": "广东", "赤峰": "内蒙古", "首尔": "海外", "釜山": "海外",
}


def infer_title_fields(title):
    if region_title_fields is not None:
        return region_title_fields(title, ROOT)
    clean = re.sub(r"\s+", " ", str(title or "")).strip()
    price_match = re.search(r"¥\s*([0-9]+(?:\.[0-9]+)?)", clean)
    before_price = clean.split("¥", 1)[0].strip()
    title_prefix = re.sub(r"^(?:广西|中国大陆)[.·]?", "", before_price).strip()
    city_token = re.split(r"[.·]", title_prefix, maxsplit=1)[0].strip()
    city = city_token if city_token in CITY_PROVINCE else next((item for item in CITY_PROVINCE if title_prefix.startswith(item)), "")
    name = title_prefix
    name = re.sub(r"^[^.·]+[.·]", "", name)
    name = re.sub(r"厨子探店$", "", name).strip() or before_price
    return {
        "name": name or clean,
        "province": CITY_PROVINCE.get(city, ""),
        "city": city,
        "averagePrice": float(price_match.group(1)) if price_match else None,
        "confidence": {"name": "title", "city": "title" if city else "none", "price": "title" if price_match else "none"},
    }


def analyze_video(video):
    if analyze_video_media is not None:
        return analyze_video_media(video, ROOT)
    fields = infer_title_fields(video.get("title", ""))
    return {
        "video": video,
        "fields": fields,
        "description": "",
        "transcript": {"status": "not-run", "text": "", "reason": "分析模块不可用，仅完成标题预填。"},
        "screenshots": [video.get("cover", "")] if video.get("cover") else [],
        "dishCandidates": [],
        "needsManual": ["具体地址", "菜品名称、价格和菜品截图", "整体评价", "坐标"],
        "source": "bilibili-page-metadata-and-title",
    }


def run_analysis_video(video, root, progress_callback, cancel_event):
    if analyze_video_media is None:
        raise RuntimeError("本地视频分析模块不可用")
    from dish_context import CONTEXT_RULES_VERSION, requires_context_refresh
    video_id = video.get("id", "")
    for saved_path in (Path(root) / "analysis-work" / video_id / "result.json", Path(root) / "analysis-results" / f"{video_id}.json"):
        try:
            saved = json.loads(saved_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if requires_context_refresh(saved):
            video = {**video, "forceAnalysis": True}
            break
    result = analyze_video_media(video, root, progress_callback=progress_callback, cancel_event=cancel_event)
    result["contextRulesVersion"] = CONTEXT_RULES_VERSION
    return result


def job_manager_for(root=None):
    root = Path(root or ROOT).resolve()
    key = str(root)
    with DATA_LOCK:
        if key not in JOB_MANAGERS:
            JOB_MANAGERS[key] = AnalysisJobManager(root, run_analysis_video)
        return JOB_MANAGERS[key]


def analysis_capabilities_cached(root=None, force=False):
    from video_analyzer import analysis_capabilities

    root = Path(root or ROOT).resolve()
    key = str(root)
    now = time.monotonic()
    with ANALYSIS_CAPABILITIES_LOCK:
        cache = ANALYSIS_CAPABILITIES_CACHE
        if not force and cache["root"] == key and cache["value"] is not None and now - cache["checkedAt"] < ANALYSIS_CAPABILITIES_TTL:
            return cache["value"]
        value = analysis_capabilities(root)
        cache.update({"root": key, "checkedAt": now, "value": value})
        return value


def analysis_capabilities_payload(root=None, force=False):
    from video_analyzer import ANALYSIS_VERSION, analysis_fingerprint

    root = Path(root or ROOT).resolve()
    return {
        **analysis_capabilities_cached(root, force=force),
        "analysisVersion": ANALYSIS_VERSION,
        "analysisFingerprint": analysis_fingerprint(root),
    }


def clear_analysis_capabilities_cache():
    with ANALYSIS_CAPABILITIES_LOCK:
        ANALYSIS_CAPABILITIES_CACHE.update({"root": "", "checkedAt": 0.0, "value": None})


def bilibili_auth_status_cached(force=False):
    try:
        cookie_key = hashlib.sha256(get_cookie().encode("utf-8")).hexdigest()
    except Exception:
        cookie_key = "invalid"
    now = time.monotonic()
    with ANALYSIS_CAPABILITIES_LOCK:
        if not force and AUTH_STATUS_CACHE["cookieKey"] == cookie_key and AUTH_STATUS_CACHE["value"] is not None and now - AUTH_STATUS_CACHE["checkedAt"] < 60:
            return AUTH_STATUS_CACHE["value"]
        value = check_bilibili_auth_status()
        AUTH_STATUS_CACHE.update({"cookieKey": cookie_key, "checkedAt": now, "value": value})
        return value


def prepare_whisper_model(root, progress, cancel_event):
    status = analysis_capabilities_cached(root, force=True)
    if status["speech"]["ready"]:
        clear_analysis_capabilities_cache()
        return {"path": status["speech"]["modelPath"], "ready": True}
    from analysis_models import download_whisper_base
    try:
        return download_whisper_base(root, progress, cancel_event)
    finally:
        clear_analysis_capabilities_cache()


def read_pending():
    path = ROOT / "data" / "pending-videos.json"
    if not path.exists():
        return {"videos": [], "updatedAt": None}
    pending = json.loads(path.read_text(encoding="utf-8"))
    address_only = store_expansion.address_only_video_ids(ROOT)
    if address_only:
        pending["videos"] = [v for v in pending.get("videos", []) if v.get("id") not in address_only]
    return pending


def read_discovered_videos():
    """读取由浏览器公开投稿页导入的候选视频库。"""
    rows = []
    for path in (ROOT / "data" / "discovered-videos.json", ROOT / "data" / "discovered-videos-extra.json", ROOT / "data" / "recent-videos.json"):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows.extend(data if isinstance(data, list) else data.get("videos", []))
    unique = {}
    for item in rows:
        if isinstance(item, dict) and item.get("id"):
            unique[item["id"]] = item
    return list(unique.values())


def known_video_ids():
    """IDs that should not return to the review queue on every refresh."""
    known = set()
    restaurants_path = ROOT / "data" / "restaurants.json"
    if restaurants_path.exists():
        try:
            known.update(bv for item in json.loads(restaurants_path.read_text(encoding="utf-8"))
                         for bv in restaurant_storage.video_ids(item))
        except (OSError, json.JSONDecodeError):
            pass
    excluded_path = ROOT / "data" / "excluded-videos.json"
    if excluded_path.exists():
        try:
            known.update(item.get("id") for item in json.loads(excluded_path.read_text(encoding="utf-8")) if item.get("id"))
        except (OSError, json.JSONDecodeError):
            pass
    known.update(restaurant_storage.withdrawn_ids(ROOT))
    known.update(store_expansion.address_only_video_ids(ROOT))
    return known


write_json = restaurant_storage.write_json


def is_within_root(path):
    try:
        Path(path).resolve().relative_to(ROOT)
        return True
    except ValueError:
        return False


def backup_file(path):
    return restaurant_storage.backup_file(ROOT, path)


def require_text(value, field, errors, maximum=500):
    if not isinstance(value, str) or not value.strip():
        errors[field] = "不能为空"
        return ""
    value = value.strip()
    if len(value) > maximum:
        errors[field] = f"长度不能超过 {maximum} 个字符"
        return ""
    return value


def validate_video(video, errors):
    if not isinstance(video, dict):
        errors["video"] = "必须是对象"
        return ""
    video_id = require_text(video.get("id"), "video.id", errors, 80)
    if video_id and not VIDEO_ID.fullmatch(video_id):
        errors["video.id"] = "必须是有效的 B 站 BV 号"
    url = require_text(video.get("url"), "video.url", errors, 500)
    if url and not re.match(r"^https://www\.bilibili\.com/video/BV[0-9A-Za-z]+/?(?:\?.*)?$", url):
        errors["video.url"] = "必须是 B 站视频链接"
    elif url and urlparse(url).path.strip("/") != f"video/{video_id}":
        errors["video.url"] = "链接必须与 BV 号一致"
    return video_id


def validate_restaurant(restaurant, video_id):
    errors = {}
    if not isinstance(restaurant, dict):
        return {"restaurant": "必须是对象"}
    for field in ("name", "province", "city", "address"):
        restaurant[field] = require_text(restaurant.get(field), f"restaurant.{field}", errors, 300)

    longitude = restaurant.get("longitude")
    latitude = restaurant.get("latitude")
    for field, value, minimum, maximum in (
        ("longitude", longitude, -180, 180),
        ("latitude", latitude, -90, 90),
    ):
        try:
            if isinstance(value, bool):
                raise ValueError
            number = float(value)
            if not __import__("math").isfinite(number) or not minimum <= number <= maximum:
                raise ValueError
            restaurant[field] = number
        except (TypeError, ValueError):
            errors[f"restaurant.{field}"] = f"必须是 {minimum} 到 {maximum} 之间的数字"

    source_id = restaurant.get("sourceVideoId")
    if source_id and source_id != video_id:
        errors["restaurant.sourceVideoId"] = "必须与视频 BV 号一致"
    video_url = restaurant.get("videoUrl")
    if video_url and not re.match(r"^https://www\.bilibili\.com/video/BV[0-9A-Za-z]+/?(?:\?.*)?$", str(video_url)):
        errors["restaurant.videoUrl"] = "必须是 B 站视频链接"

    for field in ("averagePrice", "totalSpend", "people", "rating"):
        value = restaurant.get(field)
        if value in (None, ""):
            restaurant[field] = None
            continue
        try:
            number = float(value)
            if isinstance(value, bool) or not math.isfinite(number) or number < 0:
                raise ValueError
            if field == "people" and (number < 1 or not number.is_integer()):
                raise ValueError
            if field == "rating" and number > 5:
                raise ValueError
            restaurant[field] = number
        except (TypeError, ValueError):
            errors[f"restaurant.{field}"] = "必须是非负数字" + ("且不超过 5" if field == "rating" else "")

    if restaurant.get("rating") is not None and not str(restaurant.get("ratingEvidence") or "").strip():
        errors["restaurant.rating"] = "评分缺少证据，请留空"
    return errors


def pending_after_publish(video_id):
    path = ROOT / "data/pending-videos.json"
    pending = restaurant_storage.read_json(path) if path.exists() else {"videos": []}
    videos = [item for item in pending["videos"] if item.get("id") != video_id]
    return {**pending, "videos": videos, "updatedAt": FoodMapHandler.timestamp()}


def normalize_coordinate_system(value):
    name = str(value or "unknown").strip().lower().replace("-", "")
    return name if name in {"gcj02", "wgs84", "bd09", "unknown"} else None


def apply_coordinate_metadata(row, errors):
    system = normalize_coordinate_system(row.get("coordinateSystem"))
    precision = row.get("coordinatePrecision")
    url = row.get("coordinateSourceUrl")
    if system is None:
        errors["restaurant.coordinateSystem"] = "请选择有效坐标系"
    elif system != "unknown" and (precision not in ("shop", "building") or not store_expansion.safe_url(url)):
        errors["restaurant.coordinatePrecision"] = "已知坐标系需要点位精度和来源链接"
    elif system == "unknown":
        row.update(coordinateSystem=system, coordinatePrecision=None, coordinateSourceUrl=None,
                   coordinateConfidence="manual-pending", approximateLocation=True,
                   verificationNote="人工确认店址；坐标系尚未核验，导航请检索门店。")
    else:
        row.update(coordinateSystem=system, coordinateConfidence=f"{precision}-poi",
                   approximateLocation=precision != "shop",
                   verificationNote="建筑级点位，请核对门店入口。" if precision == "building" else "")


def expansion_publication(body, row, video_id, existing):
    doc = store_expansion.load_stores(ROOT)
    records = doc["restaurants"]
    linked = [r for r in records.values() if r.get("status") == "located"
              and any(v.get("id") == video_id for v in r.get("videos", []))]
    store_id = body.get("fromExpansionId")
    if not store_id:
        if linked and not existing:
            raise store_expansion.ExpansionError("请从新增店铺地址队列发起正式发布。", 409)
        return None
    if not isinstance(store_id, str):
        raise store_expansion.ExpansionError("地址记录编号无效")
    prior = records.get(store_id)
    if not prior or [v.get("id") for v in prior.get("videos", [])] != [video_id]:
        raise store_expansion.ExpansionError("地址记录需要对应此视频的单店发布。", 409)
    if store_expansion.is_multi_video(store_expansion.load_videos(ROOT)["videos"].get(video_id, {})):
        raise store_expansion.ExpansionError("合集或多店视频不发布地址。", 409)
    expected = body.get("expansionVersion")
    version = prior.get("version")
    retry = (existing and prior.get("status") == "published" and type(expected) is int
             and expected in {version, version - 1} and (existing.get("fromExpansionId") == store_id or any(
                 visit.get("id") == video_id and visit.get("fromExpansionId") == store_id
                 for visit in existing.get("repeatVisits", []))))
    if not retry and (prior.get("status") != "located" or type(expected) is not int or version != expected
                      or any(r.get("id") != store_id for r in linked) or existing):
        raise store_expansion.ExpansionError("地址记录已变更，请刷新后再发布。", 409)
    point = prior.get("coordinates") or {}
    if (any(store_expansion.norm(row[field]) != store_expansion.norm(prior[field])
            for field in ("name", "province", "city", "address"))
            or (row["longitude"], row["latitude"]) != (point.get("longitude"), point.get("latitude"))):
        raise store_expansion.ExpansionError("提交的分店信息或经纬度与地址记录不一致。", 409)
    row.update(fromExpansionId=store_id, coordinateSystem=point.get("system"),
               coordinatePrecision=point.get("precision"), coordinateSourceUrl=point.get("url"),
               addressEvidence=prior.get("addressEvidence"))
    if retry:
        return None
    stamp = FoodMapHandler.timestamp()
    history = list(prior.get("history", []))
    history.append({k: v for k, v in prior.items() if k != "history"})
    records[store_id] = dict(prior, status="published", version=version + 1,
                             updatedAt=stamp, publishedAt=stamp, history=history[-20:])
    return doc


def confirm_restaurant(body):
    errors = {}
    video = body.get("video")
    video_id = validate_video(video, errors)
    raw = body.get("restaurant")
    row = {key: value for key, value in raw.items() if key not in {"fromExpansionId", "repeatVisits", "addressEvidence",
                                                              "mapLongitude", "mapLatitude", "mapRouteUrl"}} if isinstance(raw, dict) else raw
    errors.update(validate_restaurant(row, video_id))
    if body.get("singleStoreVerified") is not True:
        errors["singleStoreVerified"] = "请核对并确认一条视频只对应一家店"
    if errors:
        return 400, {"error": "提交内容未通过校验", "fields": errors}
    with DATA_LOCK:
        restaurant_storage.recover(ROOT)
        if ("合集" in str(video.get("title", "")) or video_id in {
                r.get("id") for r in restaurant_storage.read_json(ROOT / "data/excluded-videos.json") or []}):
            return 400, {"error": "该视频属于排除项，不能入图"}
        restaurants = restaurant_storage.read_json(ROOT / "data/restaurants.json")
        existing = next((r for r in restaurants if video_id in restaurant_storage.video_ids(r)), None)
        try:
            expansion = expansion_publication(body, row, video_id, existing)
        except store_expansion.ExpansionError as error:
            return error.status, {"error": str(error)}
        apply_coordinate_metadata(row, errors)
        dishes, dish_errors, merged_count = validate_reviewed_dishes(
            video_id, row.get("dishes", []), strict_prices=True, persist_images=existing is None)
        errors.update({f"restaurant.{field}": message for field, message in dish_errors.items()})
        row["dishes"] = dishes
        if existing and existing.get("sourceVideoId") != video_id:
            if not store_expansion.same_formal_branch(existing, row):
                return 409, {"error": "该视频已关联其他分店，请核对复访记录"}
            return 200, {"confirmed": existing["name"], "duplicate": True, "repeatVisit": True}
        if existing:
            fields = [key for key, value in row.items() if key not in {
                "id", "status", "coverImage", "sourceVideoId", "videoUrl", "sourceVideoTitle",
                "verificationNote", "dishVerificationStatus", "storeConfidence",
            } and value != existing.get(key)]
            if any(key.startswith("restaurant.dishes") for key in errors) and "dishes" not in fields:
                fields.append("dishes")
            if fields or errors:
                return 409, {"error": "该视频已有正式门店，请核对当前版本后再追加菜品。",
                             "code": "restaurant-exists", "restaurantVersion": restaurant_version(existing),
                             "changedFields": fields, "fields": errors}
            return 200, {"confirmed": existing["name"], "duplicate": True, "mergedDuplicates": 0}
        if errors:
            return 400, {"error": "提交内容未通过校验", "fields": errors}
        matches = [r for r in restaurants if store_expansion.same_formal_branch(r, row)]
        if len(matches) > 1:
            return 409, {"error": "正式地图有多条同名同址记录，请先核对门店身份"}
        if matches:
            store = matches[0]
            if body.get("linkVisitTo") != store["id"]:
                return 409, {"code": "repeat-visit", "storeId": store["id"], "name": store["name"],
                             "address": store["address"], "error": "该分店已有点位，可关联为复访视频"}
            visit = {"id": video_id, "url": store_expansion.video_url(video_id), "title": video.get("title", "")}
            if expansion:
                visit["fromExpansionId"] = body["fromExpansionId"]
            store.setdefault("repeatVisits", []).append(visit)
            extras = {"pending-videos.json": pending_after_publish(video_id)}
            if expansion:
                extras["store-expansion-restaurants.json"] = expansion
            restaurant_storage.save_restaurants(ROOT, restaurants, extras)
            return 200, {"confirmed": store["name"], "duplicate": False, "repeatVisit": True}
        if body.get("linkVisitTo"):
            return 409, {"error": "关联目标已变化，请重新核对门店"}
        row = materialize_restaurant_images(row, video_id)
        row.update(id=f"video-{video_id}", videoUrl=video["url"], sourceVideoTitle=video.get("title", ""),
                   status="manual-confirmed", storeConfidence="verified",
                   dishVerificationStatus=dish_verification_status(dishes))
        extras = {"pending-videos.json": pending_after_publish(video_id)}
        if expansion is not None:
            extras["store-expansion-restaurants.json"] = expansion
        restaurant_storage.save_restaurants(ROOT, [row, *restaurants], extras)
        return 200, {"confirmed": row["name"], "duplicate": False, "mergedDuplicates": merged_count}


def dish_verification_status(dishes):
    if not dishes:
        return "no-evidence"
    return "verified" if all(d.get("verificationStatus") == "verified" for d in dishes) else "pending"


def restaurant_version(restaurant):
    payload = json.dumps(restaurant, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def safe_dish_image(video_id, value):
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.replace("%5C", "/").replace("\\", "/").lstrip("/")
    source = (ROOT / normalized).resolve()
    allowed = (
        (ROOT / "analysis-work" / video_id).resolve(),
        (ROOT / "assets" / "images" / "analysis" / video_id).resolve(),
    )
    if not any(source.is_relative_to(folder) for folder in allowed) or not source.is_file():
        return None
    if source.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"} or source.stat().st_size > 15_000_000:
        return None
    try:
        from PIL import Image
        with Image.open(source) as image:
            image.verify()
    except Exception:
        return None
    return source


def analysis_assets_report(video_id):
    if not re.fullmatch(r"BV[0-9A-Za-z]+", str(video_id or "")):
        return 400, {"error": "无效的视频编号"}
    result_path = ROOT / "analysis-results" / f"{video_id}.json"
    try:
        result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return 404, {"error": "没有找到这条视频的分析结果"}
    except (OSError, json.JSONDecodeError):
        return 500, {"error": "分析结果无法读取"}
    if not isinstance(result, dict):
        return 422, {"error": "分析结果结构无效"}

    available = []
    seen = set()

    def check(value):
        if not isinstance(value, str) or not value.strip():
            return False
        normalized = value.replace("%5C", "/").replace("\\", "/")
        if normalized not in seen:
            seen.add(normalized)
            if safe_dish_image(video_id, normalized):
                available.append(normalized)
        return normalized in available

    screenshots = result.get("screenshots") if isinstance(result.get("screenshots"), list) else []
    missing_screenshots = sum(not check(value) for value in screenshots)
    missing_candidate_images = 0
    missing_context_images = 0
    candidates = result.get("dishCandidates") if isinstance(result.get("dishCandidates"), list) else []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        image = candidate.get("image")
        if image and not check(image):
            missing_candidate_images += 1
        context_images = candidate.get("contextImages")
        if isinstance(context_images, list):
            missing_context_images += sum(not check(value) for value in context_images)
        image_candidates = candidate.get("imageCandidates")
        if isinstance(image_candidates, list):
            for entry in image_candidates:
                value = entry.get("image") if isinstance(entry, dict) else entry
                if value and not check(value):
                    missing_context_images += 1
    manual_path = ROOT / "analysis-work" / video_id / "manual-frame-index.json"
    try:
        manual_index = json.loads(manual_path.read_text(encoding="utf-8"))
        for value in manual_index.values():
            check(value)
    except (OSError, json.JSONDecodeError):
        pass
    return 200, {
        "videoId": video_id,
        "availableImages": available,
        "missingScreenshots": missing_screenshots,
        "missingCandidateImages": missing_candidate_images,
        "missingContextImages": missing_context_images,
    }


def analysis_diagnostics(video_id):
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", str(video_id or "")):
        return 400, {"error": "无效的视频编号"}
    result_path = ROOT / "analysis-results" / f"{video_id}.json"
    workdir = ROOT / "analysis-work" / video_id
    try:
        result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        result = {}
    media = result.get("media") if isinstance(result.get("media"), dict) else {}
    download_info = result.get("mediaDownload") or {}
    if not download_info:
        try:
            download_info = json.loads((workdir / "media-download.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            download_info = {}
    subtitle = result.get("subtitle") if isinstance(result.get("subtitle"), dict) else {}
    ocr = result.get("ocr") if isinstance(result.get("ocr"), dict) else {}
    coverage = result.get("frameCoverage") if isinstance(result.get("frameCoverage"), dict) else {}
    reasons = []
    if not media.get("width"):
        media_path = workdir / "video.m4s"
        if not media_path.is_file():
            reasons.append("video-missing")
        else:
            try:
                from video_analyzer import ffmpeg_path, inspect_video
                probed = inspect_video(media_path, ffmpeg_path(), decode_frame=True)
                if probed:
                    media = {**probed, "bytes": media_path.stat().st_size, "status": "available-local"}
                else:
                    reasons.append("video-unreadable")
            except Exception:
                reasons.append("video-unreadable")
    if not result.get("screenshots"):
        reasons.append("no-frames")
    if ocr.get("status") in {"no-input", "failed", "model-unavailable"}:
        reasons.append("ocr-" + str(ocr.get("status")))
    if subtitle.get("reasonCode"):
        reasons.append(str(subtitle["reasonCode"]))
    audit = result.get("candidateAudit") if isinstance(result.get("candidateAudit"), dict) else {}
    reject_reasons = {}
    for item in audit.get("rejected", []):
        reason = str(item.get("reason") or "unknown") if isinstance(item, dict) else "unknown"
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1
    return 200, {
        "videoId": video_id, "appVersion": APP_VERSION,
        "analysisVersion": result.get("analysisVersion", ""),
        "analysisComplete": result.get("analysisComplete") is True,
        "mediaStatus": "available" if media.get("width") else "unavailable",
        "media": media,
        "mediaDownload": download_info,
        "subtitle": {"status": subtitle.get("status", "not-run"), "reasonCode": subtitle.get("reasonCode", ""), "loginState": subtitle.get("loginState", ""), "warnings": subtitle.get("warnings", [])},
        "frameCoverage": coverage,
        "ocr": {key: ocr.get(key, 0) for key in ("status", "inputFrames", "processedFrames", "textFrames")},
        "candidateCount": len(result.get("dishCandidates", [])),
        "clueCount": sum(item.get("reviewTier") == "clue" for item in result.get("dishCandidates", [])),
        "filteredMentions": result.get("filteredMentions", []),
        "decisions": audit.get("decisions", []),
        "rejectedCandidateReasons": reject_reasons,
        "reasonCodes": list(dict.fromkeys(reasons)),
    }


def create_manual_frame_job(video_id, body):
    if not VIDEO_ID.fullmatch(str(video_id or "")):
        return 400, {"error": "无效的视频编号"}
    result_path = ROOT / "analysis-results" / f"{video_id}.json"
    try:
        result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return 404, {"error": "请先完成此视频分析，再生成人工选图"}
    revision = str(body.get("expectedAnalysisRevision") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", revision) or revision != result.get("analysisRevision"):
        return 409, {"error": "分析结果已更新，请重新打开核对表后再取图"}
    mode = str(body.get("mode") or "manual")
    duration = (result.get("media") or {}).get("duration")
    try:
        if mode == "expand":
            candidate_id = str(body.get("candidateId") or "")
            candidate = next((item for item in result.get("dishCandidates", []) if item.get("candidateId") == candidate_id), None)
            if candidate is None:
                return 400, {"error": "找不到此菜品候选，请刷新核对表"}
            anchor = float(candidate.get("sourceTime"))
            start, end = max(0.0, anchor - 5.0), min(float(duration or 0), anchor + 15.0)
        elif mode == "manual":
            start, end = float(body.get("startTime")), float(body.get("endTime"))
        else:
            return 400, {"error": "截图模式无效"}
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or end - start > 20 or not duration or end > float(duration):
            return 400, {"error": "请选择视频内不超过 20 秒的有效截图区间"}
    except (TypeError, ValueError):
        return 400, {"error": "截图起止时间必须是有效数字"}
    from video_analyzer import generate_manual_frames
    operation = lambda progress, event: generate_manual_frames(ROOT, video_id, start, end, progress, event)
    job = job_manager_for().create_operation("manual-frames", operation)
    return 202, {"job": job, "target": 12}


def _reviewed_dish_key(dish):
    if dish_dedup_key is not None:
        return dish_dedup_key(dish) + "|" + str(dish.get("priceCurrency") or "")
    return re.sub(r"\s+", "", str(dish.get("name") or "").strip().casefold()) + "|" + str(dish.get("priceCurrency") or "")


def _merge_reviewed_dishes(dishes):
    """Merge exact dish variants while preserving evidence and price conflicts."""
    grouped = {}
    order = []
    merged_count = 0
    original_quotes = {}
    for dish in dishes:
        key = _reviewed_dish_key(dish)
        original_quotes.setdefault(key, [])
        for quote in dish.get("priceObservations", []):
            if quote not in original_quotes[key]: original_quotes[key].append(quote)
        if key not in grouped:
            grouped[key] = dict(dish)
            grouped[key]["evidence"] = [dish.get("evidence", "")] if dish.get("evidence") else []
            grouped[key]["priceObservations"] = []
            if dish.get("price") not in (None, ""):
                grouped[key]["priceObservations"].append({"price": dish.get("price"), "evidence": dish.get("priceEvidence", ""), "sourceTime": dish.get("priceTime", dish.get("sourceTime")), "unit": dish.get("priceUnit", ""), "quantity": dish.get("quantity"), "quantityUnit": dish.get("quantityUnit", "")})
            order.append(key)
            continue
        merged_count += 1
        target = grouped[key]
        evidence = str(dish.get("evidence") or "").strip()
        if evidence and evidence not in target["evidence"]:
            target["evidence"].append(evidence)
        description = str(dish.get("description") or "").strip()
        if description and description not in str(target.get("description") or ""):
            target["description"] = "；".join(value for value in (str(target.get("description") or "").strip(), description) if value)
        if dish.get("price") not in (None, ""):
            observation = {"price": dish.get("price"), "evidence": dish.get("priceEvidence", ""), "sourceTime": dish.get("priceTime", dish.get("sourceTime")), "unit": dish.get("priceUnit", ""), "quantity": dish.get("quantity"), "quantityUnit": dish.get("quantityUnit", "")}
            if observation not in target["priceObservations"]:
                target["priceObservations"].append(observation)
    output = []
    for key in order:
        dish = grouped[key]
        prices = sorted({float(item["price"]) for item in dish.get("priceObservations", []) if item.get("price") not in (None, "")})
        if len(prices) == 1:
            dish["price"] = prices[0]
            dish["priceEvidence"] = next((item.get("evidence", "") for item in dish["priceObservations"] if float(item.get("price")) == prices[0]), dish.get("priceEvidence", ""))
            dish["priceStatus"] = "known"
            basis = next((item for item in dish["priceObservations"] if float(item.get("price")) == prices[0]), {})
            dish["priceUnit"] = basis.get("unit") or dish.get("priceUnit", "")
            dish["priceTime"] = basis.get("sourceTime", dish.get("priceTime"))
            dish["quantity"] = basis.get("quantity", dish.get("quantity"))
            dish["quantityUnit"] = basis.get("quantityUnit", dish.get("quantityUnit", ""))
        elif len(prices) > 1:
            dish["price"] = None
            dish["priceConflict"] = True
            dish["priceStatus"] = "conflict"
            dish["priceEvidence"] = "；".join(str(item.get("evidence") or f"{item['price']}元") for item in dish["priceObservations"])
        else:
            statuses = {str(item.get("priceStatus") or "unknown") for item in dishes if _reviewed_dish_key(item) == key}
            confirmed = all(item.get("priceReviewConfirmed") is True for item in dishes if _reviewed_dish_key(item) == key)
            dish["priceStatus"] = "not_mentioned" if statuses == {"not_mentioned"} and confirmed else "unknown"
            dish["price"] = None
        dish["evidence"] = "；".join(item for item in dish.get("evidence", []) if item)[:1000]
        selected_quotes = dish.pop("priceObservations", [])
        dish["priceObservations"] = list(original_quotes[key])
        for quote in selected_quotes:
            quote = {**quote, "currency": dish.get("priceCurrency"), "time": quote.get("sourceTime")}
            quote.pop("sourceTime", None)
            quote = {k: v for k, v in quote.items() if v is not None and v != ""}
            if quote not in dish["priceObservations"]: dish["priceObservations"].append(quote)
        output.append(dish)
    return output, merged_count


def validate_reviewed_dishes(video_id, dishes, *, strict_prices=False, persist_images=True):
    errors = {}
    if not isinstance(dishes, list) or len(dishes) > 100:
        return None, {"dishes": "菜品必须是数组，单店最多 100 道"}, 0
    output = []
    for index, dish in enumerate(dishes):
        prefix = f"dishes[{index}]"
        if not isinstance(dish, dict):
            errors[prefix] = "必须是对象"
            continue
        name = str(dish.get("name") or "").strip()
        if not name or len(name) > 120:
            errors[f"{prefix}.name"] = "请填写不超过 120 字的菜名"
        evidence = dish.get("evidence", "")
        if isinstance(evidence, list):
            evidence = "；".join(str(item).strip() for item in evidence if str(item).strip())
        evidence = str(evidence or "").strip()
        if dish.get("evidenceOnly") or dish.get("confidence") == "comment":
            errors[f"{prefix}.evidence"] = "候选未核对，不能直接入图"
        if not evidence or len(evidence) > 1000:
            errors[f"{prefix}.evidence"] = "请填写视频语音或烧录字幕中的原文证据"
        image_source = safe_dish_image(video_id, dish.get("image"))
        if image_source is None:
            errors[f"{prefix}.image"] = "请选择此视频中存在且可读取的菜品特写，不能使用封面"
        try:
            source_time = dish.get("sourceTime")
            if isinstance(source_time, bool):
                raise ValueError
            source_time = float(source_time)
            if not math.isfinite(source_time) or source_time < 0:
                raise ValueError
        except (TypeError, ValueError):
            errors[f"{prefix}.sourceTime"] = "请选择有效的视频时间"
            source_time = None
        price = dish.get("price")
        if price in (None, ""):
            price = None
        else:
            try:
                if isinstance(price, bool):
                    raise ValueError
                price = float(price)
                if not math.isfinite(price) or price < 0:
                    raise ValueError
            except (TypeError, ValueError):
                errors[f"{prefix}.price"] = "价格必须是非负数字"
                price = None
        currency = dish.get("priceCurrency") or None
        if currency not in PRICE_CURRENCIES:
            errors[f"{prefix}.priceCurrency"] = "请选择人民币、港币、泰铢、澳门币、韩元或其他"
        basis = str(dish.get("priceBasis") or "manual")
        if basis not in {"manual", "video-quoted", "video-converted"}:
            errors[f"{prefix}.priceBasis"] = "价格来源无效"
        observations = dish.get("priceObservations", [])
        clean_observations = []
        if not isinstance(observations, list) or len(observations) > 100:
            errors[f"{prefix}.priceObservations"] = "报价旁证最多100条"
        else:
            for quote in observations:
                try:
                    if not isinstance(quote, dict): raise ValueError
                    value, stamp = quote.get("price"), quote.get("time", quote.get("sourceTime"))
                    if isinstance(value, bool) or isinstance(stamp, bool): raise ValueError
                    value, stamp = float(value), float(stamp)
                    if not math.isfinite(value) or value < 0 or not math.isfinite(stamp) or stamp < 0: raise ValueError
                    text = str(quote.get("evidence") or "").strip()
                    if not text or len(text) > 1000: raise ValueError
                    qcurrency = quote.get("currency") or "UNKNOWN"
                    if qcurrency not in OBSERVATION_CURRENCIES: raise ValueError
                    cleaned = {"price": value, "currency": qcurrency, "time": stamp, "evidence": text}
                    for field in ("source", "unit", "basis", "verification", "originalSymbol", "quantityUnit", "variant"):
                        if quote.get(field): cleaned[field] = str(quote[field])[:200]
                    if quote.get("quantity") is not None:
                        count = quote["quantity"]
                        if isinstance(count, bool) or not math.isfinite(float(count)) or float(count) < 0: raise ValueError
                        cleaned["quantity"] = float(count)
                    if cleaned not in clean_observations: clean_observations.append(cleaned)
                except (ValueError, TypeError):
                    errors[f"{prefix}.priceObservations"] = "报价旁证必须有合法金额、币种、原文和时间"
        currency_evidence = dish.get("priceCurrencyEvidence", [])
        if not isinstance(currency_evidence, list) or len(currency_evidence) > 100 or any(not isinstance(q, dict) or not isinstance(q.get("text"), str) or len(q["text"]) > 1000 for q in currency_evidence):
            errors[f"{prefix}.priceCurrencyEvidence"] = "币种证据格式无效"
            currency_evidence = []
        price_evidence = str(dish.get("priceEvidence") or "").strip()
        price_status = str(dish.get("priceStatus") or ("known" if price is not None else "unknown"))
        price_review_confirmed = dish.get("priceReviewConfirmed") is True
        if price_status not in {"known", "unknown", "not_mentioned", "conflict"}:
            errors[f"{prefix}.priceStatus"] = "价格状态无效"
        elif price_status == "conflict":
            errors[f"{prefix}.priceStatus"] = "请先核对不同报价或规格，再选择价格状态"
        elif price_status == "known" and price is None:
            errors[f"{prefix}.price"] = "选择“视频中有报价”时必须填写核实后的价格"
        elif price_status != "known" and price is not None:
            errors[f"{prefix}.price"] = "只有选择“视频中有报价”时才能保存数字价格"
        if price_status == "not_mentioned" and not price_review_confirmed:
            errors[f"{prefix}.priceReviewConfirmed"] = "请确认已经检查原视频且确实没有提到价格"
        if price_status != "known" and price_evidence:
            errors[f"{prefix}.priceEvidence"] = "没有已核实报价时不能保存价格证据"
        if price_status == "known" and strict_prices and not currency:
            errors[f"{prefix}.priceCurrency"] = "有报价时请选择币种"
        if price_status == "known" and not price_evidence:
            errors[f"{prefix}.priceEvidence"] = "有价格时必须填写视频价格证据"
        price_unit = str(dish.get("priceUnit") or "").strip()
        quantity_unit = str(dish.get("quantityUnit") or "").strip()
        if len(price_unit) > 40 or len(quantity_unit) > 40:
            errors[f"{prefix}.priceUnit"] = "价格规格或数量单位不能超过 40 字"
        price_time = dish.get("priceTime")
        if price_time in (None, ""):
            price_time = None
        else:
            try:
                if isinstance(price_time, bool):
                    raise ValueError
                price_time = float(price_time)
                if not math.isfinite(price_time) or price_time < 0:
                    raise ValueError
            except (TypeError, ValueError):
                errors[f"{prefix}.priceTime"] = "报价时间必须为有效的非负数字"
                price_time = None
        quantity = dish.get("quantity")
        if quantity in (None, ""):
            quantity = None
        else:
            try:
                if isinstance(quantity, bool):
                    raise ValueError
                quantity = float(quantity)
                if not math.isfinite(quantity) or quantity < 0:
                    raise ValueError
            except (TypeError, ValueError):
                errors[f"{prefix}.quantity"] = "数量必须为非负数字"
                quantity = None
        image_time = dish.get("imageTime")
        if image_time in (None, ""):
            image_time = None
        else:
            try:
                if isinstance(image_time, bool):
                    raise ValueError
                image_time = float(image_time)
                if not math.isfinite(image_time) or image_time < 0:
                    raise ValueError
            except (ValueError, TypeError):
                errors[f"{prefix}.imageTime"] = "截图时间必须为有效的非负数字"
                image_time = None
        # 多图（可选）：主图之外再挂几张同菜画面，供抽屉里翻看。
        # 只做「可读性」校验，不强制；缺省或空数组都合法，老数据不受影响。
        extra_images = dish.get("images")
        clean_extra = []
        if extra_images is not None:
            if not isinstance(extra_images, list) or len(extra_images) > MAX_DISH_IMAGES:
                errors[f"{prefix}.images"] = f"菜品图片最多 {MAX_DISH_IMAGES} 张"
            else:
                for raw in extra_images:
                    source = safe_dish_image(video_id, raw)
                    if source is None:
                        errors[f"{prefix}.images"] = "附加图片必须是此视频中存在且可读取的菜品特写"
                        break
                    normalized = raw.replace("%5C", "/").replace("\\", "/").lstrip("/")
                    if normalized not in clean_extra:
                        clean_extra.append(normalized)
        if any(errors.get(f"{prefix}.{field}") for field in ("name", "evidence", "image", "sourceTime", "imageTime", "price", "priceEvidence", "priceStatus", "priceReviewConfirmed", "priceTime", "quantity", "priceUnit", "priceCurrency", "priceBasis", "priceObservations", "priceCurrencyEvidence", "images")):
            continue
        image_path = dish_image_path(image_source, video_id, persist_images)
        extra_paths = []
        for normalized in clean_extra:
            source = safe_dish_image(video_id, normalized)
            if source is not None:
                path = dish_image_path(source, video_id, persist_images)
                if path != image_path and path not in extra_paths:
                    extra_paths.append(path)
        if price_status == "not_mentioned":
            currency, basis, clean_observations, currency_evidence = None, None, [], []
            price_unit, quantity, quantity_unit = "", None, ""
        output.append({
            "priceCurrency": currency, "priceBasis": basis, "priceObservations": clean_observations, "priceCurrencyEvidence": currency_evidence,
            "name": name, "price": price, "priceStatus": price_status, "priceReviewConfirmed": price_review_confirmed,
            "priceUnit": price_unit, "quantity": quantity, "quantityUnit": quantity_unit,
            "priceTime": price_time if price_status == "known" else None,
            "description": str(dish.get("description") or "").strip(),
            "image": image_path, "images": extra_paths, "evidence": evidence,
            "priceEvidence": price_evidence if price is not None else "", "sourceTime": source_time,
            "imageTime": image_time,
            "variant": str(dish.get("variant") or "").strip(),
            "verificationStatus": "needs-review" if price_status == "unknown" else "verified",
        })
    merged, merged_count = _merge_reviewed_dishes(output)
    for dish in merged:
        if dish.get("priceStatus") in {"unknown", "conflict"}:
            dish["verificationStatus"] = "needs-review"
    return merged, errors, merged_count


def dish_identity(dish):
    def normalize(value):
        return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())

    return normalize(dish.get("name")), normalize(dish.get("variant"))


EDITABLE_DISH_FIELDS = frozenset("""
    name variant price priceCurrency priceStatus priceBasis priceReviewConfirmed priceObservations
    priceCurrencyEvidence priceEvidence priceUnit priceTime quantity quantityUnit description
    evidence sourceTime image images imageTime
""".split())
PRICE_FIELDS = {k for k in EDITABLE_DISH_FIELDS if k.startswith("price")} | {"quantity", "quantityUnit"}


def apply_dish_edits(video_id, previous, body):
    """Each edit targets one immutable row of the expected restaurant version."""
    edits = body["edits"]
    submitted = body["dishes"]
    if not isinstance(edits, list) or len(edits) > len(previous):
        return 400, {"error": "无效的菜品修改清单"}
    rows = list(previous)
    seen, consumed, errors = set(), set(), {}
    for action in edits:
        if not isinstance(action, dict):
            return 400, {"error": "修改项格式无效"}
        i = action.get("index")
        if type(i) is not int or not 0 <= i < len(previous) or i in seen:
            return 400, {"error": "原菜品位置无效或重复"}
        seen.add(i)
        old = previous[i]
        if action.get("digest") != restaurant_version(old):
            return 409, {"error": "原菜品已改变，请重新加载"}
        if action.get("remove") is True:
            if set(action) != {"index", "digest", "remove"}:
                return 400, {"error": "不能同时移除和修改"}
            rows[i] = None
            continue
        j = action.get("item")
        if type(j) is not int or j in consumed or not 0 <= j < len(submitted):
            return 400, {"error": "修改内容无效或重复"}
        consumed.add(j)
        patch = submitted[j]
        if not isinstance(patch, dict) or not patch or patch.keys() - EDITABLE_DISH_FIELDS:
            return 400, {"error": "菜品修改字段无效"}
        if "priceStatus" in patch and patch["priceStatus"] != old.get("priceStatus") and "price" not in patch:
            return 400, {"error": "请一并提交价格及状态"}
        rows[i] = (j, old, patch)
    rows = [r for r in rows if r is not None]
    rows.extend((j, {}, item) for j, item in enumerate(submitted) if j not in consumed)
    if len(rows) > 100 or (not rows and body.get("noEvidence") is not True):
        return 400, {"error":"单店最多 100 道。移除最后一道后请明确确认暂无证据。"}
    if rows and body.get("noEvidence") is True:
        return 400, {"error": "存在菜品，不能标记暂无证据"}
    for i, entry in enumerate(rows):
        if not isinstance(entry, tuple):
            continue
        j, old, patch = entry
        if not isinstance(patch, dict):
            return 400, {"error": "无效菜品"}
        combined = {**old, **patch}
        if old and combined == old:
            rows[i] = old
            continue
        if old and patch.keys() & PRICE_FIELDS:
            # Preserve previous raw quotations when adopting a different price.
            for key in ("priceObservations", "priceCurrencyEvidence"):
                if key in patch and isinstance(patch[key], list) and isinstance(old.get(key), list):
                    combined[key] = old[key] + [q for q in patch[key] if q not in old[key]]
        checked, fields, _ = validate_reviewed_dishes(
            video_id, [combined], strict_prices=not old or bool(patch.keys() & PRICE_FIELDS))
        if fields:
            errors.update({k.replace("dishes[0]", f"dishes[{j}]"):v for k,v in fields.items()})
            continue
        clean = checked[0]
        if old:
            keys = set(patch)
            if keys & PRICE_FIELDS:
                keys |= PRICE_FIELDS | {"verificationStatus"}
            clean = {**old, **{k:clean[k] for k in keys if k in clean}}
        rows[i] = clean
    if errors:
        return 400, {"error":"菜品没有通过核验", "fields":errors}
    keys = [(*dish_identity(row), row.get("priceCurrency")) for row in rows]
    if len(keys) != len(set(keys)) and rows != previous:
        return 400, {"error": "存在同名、同规格、同币种的菜品，请核对后保存"}
    return 200, rows


def update_restaurant_dishes(video_id, body):
    if not isinstance(body, dict):
        return 400, {"error": "提交格式无效"}
    if body.get("completeReview") is True and job_manager_for().active_for_video(video_id):
        return 409, {"error": "请先停止此店正在进行的分析"}
    expected = str(body.get("expectedVersion") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return 400, {"error": "缺少有效的数据版本，请重新载入店铺资料。"}
    submitted = body.get("dishes")
    if not isinstance(submitted, list) or len(submitted) > 100:
        return 400, {"error": "菜品必须是数组，单店最多 100 道"}
    if "edits" not in body and body.get("priceContractVersion") == 1 and body.get("preserveExisting") is not True:
        missing = {f"dishes[{i}].priceCurrency": "有报价时请选择币种"
                   for i, dish in enumerate(submitted) if isinstance(dish, dict)
                   and dish.get("priceStatus") == "known" and not dish.get("priceCurrency")}
        if missing:
            return 400, {"error": "菜品没有通过核验", "fields": missing}
    with DATA_LOCK:
        restaurant_storage.recover(ROOT)
        restaurants = restaurant_storage.read_json(ROOT / "data/restaurants.json")
        target = next((row for row in restaurants if row.get("sourceVideoId") == video_id), None)
        if target is None:
            return 404, {"error": "地图中找不到此视频对应的店铺。"}
        if restaurant_version(target) != expected:
            return 409, {"error": "店铺资料已被其他修改更新，请刷新后再保存。",
                         "restaurantVersion": restaurant_version(target)}
        previous = target.get("dishes", [])
        append = body.get("preserveExisting") is True
        if append and (submitted[:len(previous)] != previous or len(submitted) <= len(previous)):
            return 400, {"error": "请保留原表中的菜品，并在末尾提交新菜。"}
        to_validate = submitted[len(previous):] if append else submitted
        errors, merged_count = {}, 0
        if "edits" in body:
            if append:
                return 400, {"error": "不可混用追加与修改模式"}
            code, dishes = apply_dish_edits(video_id, previous, body)
            if code != 200:
                return code, dishes
        elif previous and not append:
            if submitted != previous:
                return 409, {"error": "旧版整表提交可能覆盖已有菜品，请刷新后逐项修改"}
            dishes = previous
        else:
            dishes, errors, merged_count = validate_reviewed_dishes(
                video_id, to_validate, strict_prices=append or body.get("priceContractVersion") == 1)
        if errors:
            return 400, {"error": "菜品没有通过核验", "fields": errors}
        if append:
            identities = {dish_identity(dish) for dish in previous}
            if any(dish_identity(dish) in identities for dish in dishes):
                return 409, {"error": "新增菜品与已有菜品重名，请打开菜品核对处理。"}
            dishes = previous + dishes
        verification = dish_verification_status(dishes)
        if body.get("completeReview") is True:
            from review_progress import conflicting_revision
            if conflicting_revision(ROOT, video_id, "completed", body.get("expectedReviewRevision")):
                return 409, {"error": "核对状态已变更，请刷新清单后重试。"}
        if body.get("completeReview") is True and verification == "pending":
            return 400, {"error": "仍有待核菜品，请先保存草稿并核实后完成审核。"}
        if previous == dishes and ("edits" in body or previous) and not (
                not dishes and body.get("noEvidence") and target.get("dishVerificationStatus") != "no-evidence"):
            if body.get("completeReview") is True:
                from review_progress import prepare_record, read
                old = read(ROOT)
                progress, _ = prepare_record(ROOT, target, "completed", expected)
                if old != progress:
                    intents = restaurant_storage.read_json(ROOT / "data/review-completion-intents.json") or {}
                    intents[video_id] = expected
                    restaurant_storage.save_restaurants(ROOT, restaurants, {
                        "dish-review-progress.json": progress, "review-completion-intents.json": intents})
            return 200, {"updated":target["name"], "version":expected, "unchanged":True,
                         "dishes":len(previous), "mergedDuplicates":0}
        history = restaurant_storage.read_json(ROOT / "data/dish-review-history.json") or {}
        extras = {}
        if previous:
            history.setdefault(video_id, []).append({"at": FoodMapHandler.timestamp(),
                                                     "restaurant": target["name"], "dishes": previous})
            extras["dish-review-history.json"] = history
        updated = dict(target, dishes=dishes, dishEvidenceOnly=False, dishVerificationStatus=verification)
        updated["dishUpdateRevision"] = hashlib.sha256(json.dumps(dishes, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        restaurants[restaurants.index(target)] = updated
        version = restaurant_version(updated)
        if body.get("completeReview") is True:
            from review_progress import prepare_record
            progress, _ = prepare_record(ROOT, updated, "completed", version)
            extras["dish-review-progress.json"] = progress
            intents = restaurant_storage.read_json(ROOT / "data/review-completion-intents.json") or {}
            intents[video_id] = version
            extras["review-completion-intents.json"] = intents
        if append:
            extras["pending-videos.json"] = pending_after_publish(video_id)
        restaurant_storage.save_restaurants(ROOT, restaurants, extras)
        return 200, {"updated": updated["name"], "dishes": len(dishes), "mergedDuplicates": merged_count, "version": version}


def recover_confirmed_dish_updates():
    return int(restaurant_storage.recover(ROOT))


def write_dish_dedup_report():
    """Audit formal data without rewriting restaurants.json."""
    path = ROOT / "data" / "restaurants.json"
    report_path = ROOT / "data" / "dish-dedup-report.json"
    try:
        restaurants = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        restaurants = []
    duplicates = []
    for restaurant in restaurants if isinstance(restaurants, list) else []:
        groups = {}
        for dish in restaurant.get("dishes") or []:
            if not isinstance(dish, dict):
                continue
            key = _reviewed_dish_key(dish)
            groups.setdefault(key, []).append(dish)
        for key, values in groups.items():
            if len(values) > 1:
                duplicates.append({
                    "sourceVideoId": restaurant.get("sourceVideoId", ""),
                    "restaurant": restaurant.get("name", ""),
                    "dedupKey": key,
                    "name": values[0].get("name", ""),
                    "count": len(values),
                    "prices": sorted({value.get("price") for value in values if value.get("price") not in (None, "")}),
                    "images": [value.get("image", "") for value in values if value.get("image")],
                    "recommendation": "人工确认是否为不同规格；未确认前不自动合并正式数据。",
                })
    report = {
        "updatedAt": FoodMapHandler.timestamp(),
        "rule": "只审计正式数据，不自动修改 restaurants.json",
        "duplicateGroups": len(duplicates),
        "duplicates": duplicates,
    }
    write_json(report_path, report)
    return report




def analysis_frames_available(frames):
    # Resolve each shared directory once, not three times per video frame.
    parents = {}
    try:
        for item in frames:
            if not isinstance(item, str) or not item:
                return False
            path = ROOT / item
            parent = parents.get(path.parent)
            if parent is None:
                parent = path.parent.resolve()
                parents[path.parent] = parent
            if not parent.is_relative_to(ROOT):
                return False
            target = parent / path.name
            if target.is_symlink() and not target.resolve().is_relative_to(ROOT):
                return False
            if not target.is_file():
                return False
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def analysis_cache_info(video_id, fingerprint=None, parts=None):
    from dish_context import requires_context_refresh
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
        return {"valid": False, "data": {}, "candidates": [], "staleCandidates": 0, "reason": "视频编号无效"}
    path = ROOT / "analysis-results" / f"{video_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict) or not data:
        return {"valid": False, "data": {}, "candidates": [], "staleCandidates": 0, "reason": "没有可复用的分析结果"}
    raw_candidates = data.get("dishCandidates") if isinstance(data.get("dishCandidates"), list) else []
    old_candidates = [item for item in raw_candidates if isinstance(item, dict) and item.get("name") and item.get("evidenceSource") != "comment" and item.get("confidence") != "comment"]
    if analyze_video_media is None:
        return {"valid": False, "data": data, "candidates": [], "staleCandidates": len(old_candidates), "reason": "本地分析模块不可用"}
    from video_analyzer import ANALYSIS_VERSION, analysis_fingerprint, fingerprint_parts, media_cache_present
    # 指纹不等不等于整份缓存作废：分层归因后只有 core/models 变了才必须重跑，
    # 层级或提取规则变了只要原地重算（见 fingerprint_drift.py）。这里不提前返回，
    # 否则会绕过下面「帧是否还在、图片是否还能读」的安全检查。
    refresh = {}
    reason = ""
    if data.get("analysisVersion") != ANALYSIS_VERSION:
        reason = "分析规则版本已更新，旧候选仅作线索，请重新分析"
    elif data.get("analysisFingerprint") != (fingerprint or analysis_fingerprint(ROOT)):
        from fingerprint_drift import classify
        drift = classify(data, parts if parts is not None else fingerprint_parts(ROOT))
        if drift["level"] == "re-tier":
            reason = ""
            refresh = drift
        elif drift["level"] == "re-run":
            reason = "本地模型或配置已变化，旧候选仅作线索，请重新分析"
        else:
            reason = "提取规则已更新，可原地重算（无需重下视频）：%s" % drift["reason"]
    # Tier drift still needs the same evidence checks.
    if reason:
        return {"valid": False, "data": data, "candidates": [], "staleCandidates": len(old_candidates), "reason": reason}
    if requires_context_refresh(data):
        reason = "旧结果将性价比误判为菜品比较，需复用已有素材重新提取"
    elif data.get("analysisComplete") is not True or not isinstance(data.get("frameCoverage"), dict) or data["frameCoverage"].get("complete") is not True:
        reason = "全片视频帧和 OCR 尚未完成；不能把空帧结果作为有效分析"
    elif (not data.get("screenshots") or not isinstance(data.get("ocr"), dict)
          or data["ocr"].get("status", "ok") != "ok"
          or type(data["ocr"].get("inputFrames")) is not int
          or type(data["ocr"].get("processedFrames")) is not int
          or data["ocr"]["inputFrames"] != data["ocr"]["processedFrames"]
          or data["ocr"]["processedFrames"] <= 0):
        reason = "全片帧或 OCR 计数不完整；空输入不算成功分析"
    elif not isinstance(data.get("transcript"), dict) or not isinstance(data.get("screenshots"), list) or not isinstance(data.get("dishCandidates"), list):
        reason = "分析结果结构不完整，请重新分析"
    else:
        screenshots = data.get("screenshots", [])
        if not analysis_frames_available(screenshots):
            reason = "部分关键帧已缺失，请重新分析"
        elif not media_cache_present(data.get("media"), ROOT / "analysis-work" / video_id / "video.m4s"):
            reason = "本地视频缺失或与分析缓存不一致，请重新分析"
        else:
            missing_image = next((item for item in old_candidates if item.get("image") and safe_dish_image(video_id, item["image"]) is None), None)
            if missing_image is not None:
                reason = "部分菜品候选图片已缺失或损坏，请重新分析"
            else:
                return {"valid": True, "data": data, "candidates": old_candidates,
                        "staleCandidates": 0, "reason": "", **({"refresh": refresh} if refresh else {})}
    return {"valid": False, "data": data, "candidates": [], "staleCandidates": len(old_candidates), "reason": reason}


def bulk_analysis_user_paused():
    return (ROOT / 'work/dish-analysis-user-pause.json').is_file()


def picked_dishes_payload(video_id):
    """The dishes the blogger actually ate, with picture and quote, for one video.

    Read-only view of ``pickedDishes`` (see ``dish_pick.harvest``). The review
    drawer uses it as the starting point instead of the 100+ raw candidates.
    """
    data = {}
    for path in (ROOT / "analysis-work" / video_id / "result.json",
                 ROOT / "analysis-results" / f"{video_id}.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            break
        except (OSError, json.JSONDecodeError):
            continue
    return {
        "videoId": video_id,
        "shop": (data.get("fields") or {}).get("name", ""),
        "summary": data.get("pickedSummary") or {},
        "dishes": data.get("pickedDishes") or [],
        "candidates": len(data.get("dishCandidates") or []),
    }


_BACKFILL_LOCK = threading.Lock()


def _backfill_cache_fresh(cached, signature):
    return bool(cached) and cached[0] == signature and time.monotonic() - cached[1] < 300


def dish_backfill_report():
    """单飞：并发请求只重算一次，其余等锁后直接取结果。

    界面打开一次核对面板会同时打出 2–3 个 /api/dishes/backfill（打开面板、
    刷新、任务轮询），写盘后缓存失效时它们会各自跑一遍全量重算。实测冷启动
    单次要 4–10 秒，并发热算把浏览器端拖到 54 秒，Playwright 30 秒就超时。
    """
    signature = _backfill_signature()
    cached = getattr(dish_backfill_report, "cached", None)
    if _backfill_cache_fresh(cached, signature):
        return cached[2]
    with _BACKFILL_LOCK:
        cached = getattr(dish_backfill_report, "cached", None)
        if _backfill_cache_fresh(cached, signature):
            return cached[2]
        report = _compute_dish_backfill_report()
        dish_backfill_report.cached = (signature, time.monotonic(), report)
        return report


def _backfill_signature():
    signature = tuple((ROOT / "data" / name).stat().st_mtime_ns if (ROOT / "data" / name).exists() else 0 for name in ("restaurants.json", "dish-review-progress.json"))
    signature += tuple(path.stat().st_mtime_ns if path.exists() else 0 for path in (ROOT / "analysis-results", ROOT / "data/analysis-jobs", ROOT / 'work/dish-analysis-user-pause.json'))
    return signature


def _compute_dish_backfill_report():
    signature = _backfill_signature()
    from review_progress import read as read_review_progress
    with DATA_LOCK:
        restaurant_storage.recover(ROOT)
        review_progress = read_review_progress(ROOT)
        try:
            restaurants = restaurant_storage.read_json(ROOT / "data/restaurants.json") or []
        except (OSError, json.JSONDecodeError):
            restaurants = []
    from video_analyzer import analysis_fingerprint, fingerprint_parts
    parts = fingerprint_parts(ROOT) if analyze_video_media is not None else None
    fingerprint = analysis_fingerprint(ROOT, parts) if parts is not None else ""
    latest = {}
    jobs_dir = ROOT / "data" / "analysis-jobs"
    for job_path in jobs_dir.glob("*.json"):
        try:
            job = json.loads(job_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(job, dict):
            continue
        for result in job.get("results", []):
            if not isinstance(result, dict) or not result.get("id"):
                continue
            previous = latest.get(result["id"])
            if previous is None or job.get("updatedAt", "") > previous["job"].get("updatedAt", ""):
                latest[result["id"]] = {"job": job, "result": result}
    manager = job_manager_for()
    rows = []
    for restaurant in restaurants:
        video_id = restaurant.get("sourceVideoId", "")
        dishes = restaurant.get("dishes") or []
        cache = analysis_cache_info(video_id, fingerprint, parts)
        data = cache["data"]
        old_candidates = cache["staleCandidates"]
        candidates = cache["candidates"]
        latest_row = latest.get(video_id, {})
        job_result = latest_row.get("result", {})
        job = latest_row.get("job", {})
        active = manager.active_for_video(video_id)
        scan_complete = data.get('analysisComplete') is True and (data.get('frameCoverage') or {}).get('complete') is True
        verified = bool(dishes) and all(
            isinstance(dish, dict)
            and dish.get("verificationStatus") == "verified"
            and isinstance(dish.get("image"), str)
            and "/covers/" not in dish["image"].replace(chr(92), "/")
            for dish in dishes
        )
        if active:
            status = "analyzing"
            analysis_message = active.get("message", "正在处理此视频。")
        elif dishes:
            status = "verified" if verified else "dishes-needs-review"
            analysis_message = "所有菜品均已人工核验。" if verified else "已有菜品记录，请逐道复核原视频、证据时间和图片。"
        elif restaurant.get("dishVerificationStatus") == "no-evidence":
            status = "no-evidence"
            analysis_message = "已人工确认暂无足够证据，不会自动发布菜品。"
        elif cache["valid"] and candidates:
            status = "awaiting-verification"
            analysis_message = "已有语音或烧录字幕候选；逐道核对原视频后才能发布。"
        elif cache["valid"]:
            status = "analyzed-no-candidates"
            analysis_message = "视频和画面字幕已完成全片扫描，但没有生成足够可靠的菜品候选；这不代表店铺没有这些菜。"
        elif scan_complete and not cache['valid']:
            status = 'needs-rule-review'
            analysis_message = '已完成全片扫描；新规则的离线复核尚未写回，旧候选仍保留。' + cache['reason']
        elif job_result.get("status") in {"failed", "partial"}:
            status = "failed"
            frame_coverage = data.get("frameCoverage") if isinstance(data.get("frameCoverage"), dict) else {}
            ocr_data = data.get("ocr") if isinstance(data.get("ocr"), dict) else {}
            ocr_input_frames = ocr_data.get("inputFrames")
            has_full_frame_input = bool(data.get("screenshots")) and frame_coverage.get("complete") is True and isinstance(ocr_input_frames, (int, float)) and not isinstance(ocr_input_frames, bool) and ocr_input_frames > 0
            if job_result.get("status") == "partial" and not has_full_frame_input:
                analysis_message = "未获取到有效的本地视频帧，画面 OCR 尚未运行；请先重新获取或检查视频素材。B 站字幕登录/轨道状态会单独显示。"
            else:
                analysis_message = "本次扫描未完成：" + (job_result.get("error") or "；".join(job_result.get("warnings", [])[:2]) or "视频素材或全片 OCR 尚未通过验收")
        elif job_result.get("status") == "failed" or job.get("status") == "failed":
            status = "failed"
            analysis_message = job_result.get("error") or job.get("message") or "分析失败；查看任务详情后重试。"
        else:
            status = "needs-analysis"
            analysis_message = cache["reason"] if data else "尚无本版有效的分析结果。"
        retry_warning = "" if active or job_result.get("status") != "failed" or not job_result.get("error") else f"最近一次处理失败，当前仍保留可复用结果：{job_result['error']}"
        video_data = data.get("video") if isinstance(data.get("video"), dict) else {}
        rows.append({
            "reviewState": review_progress.get(video_id, {}).get("state", "pending"),
            "reviewProgress": review_progress.get(video_id, {}),
            "id": video_id, "name": restaurant.get("name", ""),
            "title": restaurant.get("sourceVideoTitle") or video_data.get("title") or restaurant.get("name", ""),
            "status": status, "dishes": len(dishes), "candidates": len(candidates),
            # The machine's answer to "which dishes did he actually eat". Counted
            # and named here so the review list can show it before the drawer
            # opens; the full rows come from /api/dishes/picked/<video>.
            "picked": {
                "count": len(data.get("pickedDishes") or []),
                "names": [row.get("name") for row in (data.get("pickedDishes") or [])][:8],
                "needsReview": sum(1 for row in (data.get("pickedDishes") or []) if row.get("publishNeedsReview")),
                "version": (data.get("pickedSummary") or {}).get("version", ""),
            },
            "staleCandidates": old_candidates, "analysisValid": cache["valid"],
            # 指纹分层的结论：fresh 直接用 / re-tier 只重定级 / re-extract 重抽 /
            # re-run 必须重跑。界面用它区分「规则更新」和「真的要重下视频」。
            "analysisRefresh": cache.get("refresh") or {},
            "scanComplete": scan_complete, "requiresRuleRefresh": scan_complete and not cache['valid'],
            "analysisStaleReason": cache["reason"], "analysisMessage": analysis_message,
            "analysisWarnings": data.get("warnings", []) if isinstance(data.get("warnings"), list) else [],
            "analysisLevel": data.get("analysisLevel", ""),
            "subtitleStatus": (data.get("subtitle") or {}).get("status", ""),
            "frameCoverage": data.get("frameCoverage", {}),
            "ocrCounts": {key: (data.get("ocr") or {}).get(key, 0) for key in ("inputFrames", "processedFrames", "textFrames")},
            "retryWarning": retry_warning, "analysisStatus": job_result.get("status", "cached" if cache["valid"] else ""),
            "analysisStage": active.get("stage", "") if active else "",
            "analysisJobId": active.get("id", "") if active else "",
            "restaurantVersion": restaurant_version(restaurant),
            "dishHashes": [restaurant_version(d) for d in restaurant.get("dishes", [])],
            "videoUrl": restaurant.get("videoUrl", f"https://www.bilibili.com/video/{video_id}/"),
            "cover": restaurant.get("coverImage", ""),
        })
    keys = ("analyzing", "needs-analysis", "needs-rule-review", "awaiting-verification", "dishes-needs-review", "analyzed-no-candidates", "no-evidence", "failed", "verified")
    report = {"appVersion": APP_VERSION, "updatedAt": FoodMapHandler.timestamp(), "total": len(rows), "counts": {key: sum(row["status"] == key and row["reviewState"] != "completed" for row in rows) for key in keys}, "reviewCounts": {state: sum(row["reviewState"] == state for row in rows) for state in ("pending", "completed")}, "restaurants": rows}
    pending_rows=[r for r in rows if r['reviewState']!='completed']
    report.update(bulkPaused=bulk_analysis_user_paused(),scanCounts={'complete':sum(r['scanComplete'] for r in pending_rows),
                  'remaining':sum(not r['scanComplete'] for r in pending_rows),
                  'ruleReview':sum(r['requiresRuleRefresh'] for r in pending_rows)})
    write_json(ROOT / "data" / "dish-backfill-report.json", report)
    return report


def archive_cover_placeholder_dishes():
    marker = ROOT / "data" / "dish-audit-migration.json"
    if marker.is_file():
        return json.loads(marker.read_text(encoding="utf-8-sig"))
    path = ROOT / "data" / "restaurants.json"
    restaurants = json.loads(path.read_text(encoding="utf-8-sig"))
    archived = {}
    removed = 0
    flagged = 0
    for restaurant in restaurants:
        kept = []
        for dish in restaurant.get("dishes") or []:
            image = str(dish.get("image") or "").replace("\\", "/")
            if "/covers/" in image or not safe_dish_image(restaurant.get("sourceVideoId", ""), image):
                archived.setdefault(restaurant.get("sourceVideoId", ""), []).append(dish)
                removed += 1
                continue
            if dish.get("verificationStatus") != "verified":
                dish["verificationStatus"] = "needs-review"
                flagged += 1
            kept.append(dish)
        restaurant["dishes"] = kept
        if not kept:
            restaurant["dishVerificationStatus"] = "pending"
    if archived:
        backup_file(path)
        write_json(ROOT / "data" / "unverified-dishes-archive.json", {"updatedAt": FoodMapHandler.timestamp(), "rule": "封面或缺失图片菜品的原始记录；仅供人工复核，不会自动发布", "videos": archived})
        restaurant_storage.save_restaurants(ROOT, restaurants)
    result = {"removedCoverOrMissingImages": removed, "realImagesMarkedForReview": flagged, "stores": len(restaurants)}
    write_json(marker, result)
    return result


def copy_published_asset(source, target):
    if source == target or target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, suffix=".tmp", delete=False) as out:
            temporary = Path(out.name)
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def dish_image_path(source, video_id, persist):
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:20]
    target = ROOT / "assets/images/analysis" / video_id / f"dish-{digest}{source.suffix.lower()}"
    if persist:
        copy_published_asset(source, target)
    return target.relative_to(ROOT).as_posix()


def materialize_image(value, video_id, kind, index=0):
    """把分析阶段的临时截图复制到可随网页一起发布的 assets 目录。"""
    if not isinstance(value, str) or not value or re.match(r"^(?:https?:|data:|/)", value, re.I):
        return value
    normalized = value.replace("%5C", "/").replace("\\", "/")
    source = (ROOT / normalized.lstrip("/")).resolve()
    if not source.is_file() or not is_within_root(source) or source.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        return None
    safe_video = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id or "video")) or "video"
    suffix = source.suffix.lower() or ".jpg"
    target_dir = ROOT / "assets" / "images" / "analysis" / safe_video
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:20]
    target = target_dir / f"{kind}-{digest}{suffix}"
    copy_published_asset(source, target)
    return f"assets/images/analysis/{safe_video}/{target.name}"


def materialize_restaurant_images(restaurant, video_id):
    result = dict(restaurant)
    # 正式店铺封面固定使用对应 B 站视频的封面；这样“补充信息”确认入图
    # 后不会把临时关键帧或远程地址写进地图数据。
    safe_video = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id or "video")) or "video"
    local_cover = ROOT / "assets" / "images" / "covers" / f"{safe_video}.jpg"
    result["sourceVideoId"] = video_id
    result["coverImage"] = f"assets/images/covers/{safe_video}.jpg" if local_cover.is_file() else materialize_image(result.get("coverImage"), video_id, "cover")
    dishes = []
    for index, dish in enumerate(result.get("dishes") or [], start=1):
        item = dict(dish)
        item["image"] = materialize_image(item.get("image"), video_id, "dish", index)
        dishes.append(item)
    result["dishes"] = dishes
    return result


def expansion_manager():
    with DATA_LOCK:
        if ROOT not in EXPANSION_MANAGERS:
            EXPANSION_MANAGERS[ROOT] = AnalysisJobManager(ROOT, None, directory="store-expansion-jobs")
        return EXPANSION_MANAGERS[ROOT]


def expansion_job_request(body):
    action = body.get("action")
    manager = expansion_manager()
    with DATA_LOCK:
        job = next(iter(manager.recent()), None)
        active = job and job["status"] in EXPANSION_ACTIVE
        if action == "cancel":
            if not active or job["id"] != body.get("jobId"):
                raise store_expansion.ExpansionError("没有可停止的当前任务", 409)
            return 200, {"job": manager.cancel(job["id"])}
        if action not in {"pilot", "inventory", "refresh", "all", "addresses"}:
            raise store_expansion.ExpansionError("请选择投稿盘点或地址查证操作")
        if active:
            raise store_expansion.ExpansionError("已有地址查证任务运行，请查看进度", 409)
        if action == "all":
            pilot = store_expansion.read(ROOT / store_expansion.PILOT_FILE, {})
            if not pilot.get("verifiedAt"):
                raise store_expansion.ExpansionError("请先完成代表视频试跑", 409)
        root = ROOT

        def run(progress, cancel):
            result = store_expansion_runner.execute(root, action, write_json, backup_file, DATA_LOCK, progress, cancel)
            return {**result, "message": "投稿盘点完成。" if action in {"inventory", "refresh"} else "本次查证结束，可查看已入图和待查记录。"}

        return 202, {"job": manager.create_operation(f"store-expansion-{action}", run)}


def with_projected_point(row):
    systems = {"gcj02": "GCJ-02", "wgs84": "WGS84", "bd09": "BD-09"}
    system = systems.get(normalize_coordinate_system(row.get("coordinateSystem")))
    lat, lon = row.get("latitude"), row.get("longitude")
    if not system or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return row
    point = store_expansion.point_on_map({**row, "coordinates": {
        "system": system, "latitude": lat, "longitude": lon,
    }})
    route = point["routeUrl"] if not row.get("approximateLocation") and row.get("coordinatePrecision") != "building" else None
    return {**row, "mapLatitude": point["latitude"], "mapLongitude": point["longitude"], "mapRouteUrl": route}


_visitor_build_lock = threading.Lock()
_visitor_cache = None


def visitor_inputs(root):
    return tuple(root / "data" / name for name in (
        "restaurants.json", "store-expansion-restaurants.json", "store-overall-reviews.json",
        "store-overall-review-readings.json"))


def visitor_evidence(root):
    records = overall_reviews.load_source(root, readonly=True)["records"]
    for bv, record in records.items():
        if not overall_reviews.VIDEO_ID.fullmatch(bv) or record.get("status") not in ("verified","no-summary"):
            continue
        work = root / "analysis-work" / bv
        if (record.get("verification") or {}).get("method") == "original-media":
            yield work / "audio.wav"
            yield work / "video.m4s"
        duration = (record.get("preparation") or {}).get("duration")
        if type(duration) not in (int,float) or not math.isfinite(duration) or duration <= 0:
            yield work / "result.json"
            yield root / "analysis-results" / (bv + ".json")


def visitor_payload(root):
    # Serialize only one build. No video JSON is decoded under the data lock.
    global _visitor_cache
    def revisions(paths):
        return tuple(map(overall_reviews.file_revision, paths))

    primary = visitor_inputs(root)
    with _visitor_build_lock:
        for _ in range(3):
            with DATA_LOCK:
                restaurant_storage.recover(root)
                key = (root, revisions(primary))
            if _visitor_cache and key == _visitor_cache[0]:
                _, paths, signature, payload = _visitor_cache
                if revisions(paths) == signature:
                    with DATA_LOCK:
                        if revisions(primary) == key[1] and not (root / restaurant_storage.TRANSACTION).exists():
                            return payload
                    continue
            paths = tuple(visitor_evidence(root))
            signature = revisions(paths)
            stores = visitor_stores(root)
            payload = json.dumps({"stores": stores}, ensure_ascii=False, allow_nan=False).encode("utf8")
            if revisions(paths) != signature:
                continue
            with DATA_LOCK:
                if revisions(primary) == key[1] and not (root / restaurant_storage.TRANSACTION).exists():
                    _visitor_cache = (key, paths, signature, payload)
                    return payload
    raise RuntimeError("店铺资料正在变更，请重试")


def visitor_stores(root):
    # Published stores and display fields only.
    rows = restaurant_storage.read_json(root / "data/restaurants.json") or []
    result = []
    for item in overall_reviews.decorate_restaurants(root, rows):
        row = with_projected_point(item)
        store = {key: row.get(key) for key in (
            "id", "name", "province", "city", "address", "cuisine", "averagePrice",
            "coverImage", "coordinatePrecision", "approximateLocation", "videoUrl")}
        store.update(latitude=row.get("mapLatitude", row.get("latitude")),
                     longitude=row.get("mapLongitude", row.get("longitude")),
                     routeUrl=row.get("mapRouteUrl"), addressOnly=False)
        store["dishes"] = [
            {key: dish.get(key) for key in ("name", "variant", "image", "price", "priceCurrency",
                                             "priceBasis", "description", "priceUnit")}
            for dish in row.get("dishes", [])
            if not (row.get("dishEvidenceOnly") or dish.get("evidenceOnly")
                    or dish.get("verificationStatus") == "needs-review")]
        system = normalize_coordinate_system(row.get("coordinateSystem"))
        if (not store.get("coordinatePrecision") or system in (None, "unknown") or
                (row.get("province") in {"香港","澳门","海外","台湾"} and system != "gcj02")):
            store.update(approximateLocation=True, routeUrl=None)
        store["quotes"] = []
        store["quoteMeta"] = []
        if row.get("overallReviewStatus") == "verified":
            for segment in (row.get("overallReview") or {}).get("segments", []):
                store["quotes"].append(segment["displayText"])
                store["quoteMeta"].append({
                    "startTime": segment["startTime"], "endTime": segment["endTime"],
                    "method": row["overallReview"]["verification"]["method"]})
        result.append(store)
    for row in store_expansion.load_stores(root)["restaurants"].values():
        if store_expansion.published_address(row):
            point = store_expansion.point_on_map(row)
            result.append({**{key: row.get(key) for key in ("id", "name", "province", "city", "address")},
                           **point, "addressOnly": True, "dishes": [], "quotes": [], "quoteMeta": [],
                           "coordinatePrecision": row["coordinates"].get("precision"),
                           "videoUrl": store_expansion.video_url(row["videos"][0]["id"]) if row["videos"] else None})
    return result


def static_file_allowed(path):
    name = path.as_posix()
    if name in {"index.html", "maintenance.html", "blindspot_review_page.html", "data/candidate-restaurants.json",
                "data/analysis-index.json", "data/regions.json"}:
        return True
    if path.parts and path.parts[0] in {"js", "css", "vendor", "assets"}:
        return path.suffix.lower() in {".js", ".css", ".map", ".svg", ".png", ".jpg", ".jpeg",
                                       ".webp", ".ico", ".gif", ".woff", ".woff2"}
    if re.fullmatch(r"analysis-results/BV[A-Za-z0-9]{10}\.json", name):
        return True
    if re.fullmatch(r"analysis-work/BV[A-Za-z0-9]{10}/[-A-Za-z0-9_./]+", name):
        return path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".wav", ".mp4", ".m4s"}
    if re.fullmatch(r"work/(?:blindspot-audit-20261027-v2|remaining24-analysis-20261028)/[-A-Za-z0-9_./]+", name):
        return "backup" not in path.parts and path.suffix.lower() in {".html", ".jpg", ".jpeg", ".png", ".mp4", ".wav", ".json"}
    return False


class FoodMapHandler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Food-Map-Version", APP_VERSION)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 2_000_000:
            raise ValueError("请求内容过大")
        if not length:
            return {}
        result = json.loads(self.rfile.read(length))
        if not isinstance(result, dict):
            raise ValueError("请求必须是 JSON 对象")
        return result

    def local_host(self):
        host = self.headers.get("Host")
        port = self.server.server_port
        if len(self.headers.get_all("Host", [])) != 1 or host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.send_json(400, {"error": "请使用本机地图地址"})
            return None
        return host

    def do_POST(self):
        host = self.local_host()
        if not host:
            return
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        if ((origin is not None and origin != f"http://{host}") or
                (site is not None and site != "same-origin")):
            self.send_json(403, {"error": "请从本机地图提交操作"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "请求必须使用 application/json"})
            return
        try:
            with DATA_LOCK:
                restaurant_storage.recover(ROOT)
            route = urlparse(self.path).path
            if route == "/api/import-discovered":
                batch = self.read_json().get("videos")
                if not isinstance(batch, list) or len(batch) > 500:
                    raise ValueError("videos must contain at most 500 items")
                imported = {}
                for item in batch:
                    if not isinstance(item, dict) or not VIDEO_ID.fullmatch(str(item.get("id", ""))):
                        continue
                    imported[item["id"]] = {"id": item["id"], "title": str(item.get("title", ""))[:500],
                                            "cover": str(item.get("cover", ""))[:1000],
                                            "url": f"https://www.bilibili.com/video/{item['id']}/"}
                with DATA_LOCK:
                    path = ROOT / "data/discovered-videos.json"
                    current = restaurant_storage.read_json(path) or []
                    if isinstance(current, dict):
                        current = current.get("videos", [])
                    combined = {item["id"]: item for item in current if item.get("id")}
                    combined.update(imported)
                    if list(combined.values()) != current:
                        backup_file(path)
                        write_json(path, list(combined.values()))
                self.send_json(200, {"imported": len(imported), "total": len(combined)})
                return
            if route.startswith("/api/store-expansion/"):
                match = re.fullmatch(r"/api/store-expansion/restaurants/(new|[0-9a-f]{32})", route)
                try:
                    if route == "/api/store-expansion/jobs":
                        status, payload = expansion_job_request(self.read_json())
                        self.send_json(status, payload)
                    elif match:
                        with DATA_LOCK:
                            restaurant_storage.recover(ROOT)
                            record = store_expansion.save_store(ROOT, match[1], self.read_json(), write_json, backup_file)
                        self.send_json(200, {"restaurant": record})
                    else:
                        self.send_json(404, {"error": "地址扩充接口不存在"})
                except store_expansion.ExpansionError as error:
                    self.send_json(error.status, {"error": str(error)})
                return
            overall_match = re.fullmatch(r"/api/restaurants/(BV[A-Za-z0-9]{10})/overall-review", route)
            if overall_match:
                try:
                    with DATA_LOCK:
                        restaurant_storage.recover(ROOT)
                        payload = overall_reviews.save_review(ROOT, overall_match[1], self.read_json())
                    self.send_json(200, payload)
                except overall_reviews.ReviewError as error:
                    self.send_json(error.status, {"error": str(error), "fields": error.fields})
                return
            review_match = re.fullmatch(r"/api/restaurants/(BV[A-Za-z0-9]+)/review-state", route)
            if review_match:
                from review_progress import conflicting_revision, prepare_record
                body = self.read_json()
                if body.get("state") not in {"pending", "completed"}:
                    self.send_json(400, {"error": "无效核对状态"})
                    return
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    restaurants = json.loads((ROOT / "data/restaurants.json").read_text(encoding="utf-8-sig"))
                    row = next((r for r in restaurants if r.get("sourceVideoId") == review_match[1]), None)
                    if row is None:
                        self.send_json(404, {"error": "店铺不存在"})
                        return
                    if restaurant_version(row) != body.get("expectedVersion"):
                        self.send_json(409, {"error": "店铺已修改，请刷新后重试"})
                        return
                    if conflicting_revision(ROOT, review_match[1], body["state"], body.get("expectedReviewRevision")):
                        self.send_json(409, {"error": "核对状态已变更，请刷新清单后重试。"})
                        return
                    if job_manager_for().active_for_video(review_match[1]):
                        self.send_json(409, {"error": "请先停止此店正在进行的分析"})
                        return
                    if body["state"] == "completed" and row.get("dishVerificationStatus") == "pending" and any(
                            d.get("verificationStatus") == "needs-review" for d in row.get("dishes", [])):
                        self.send_json(400, {"error": "仍有待核菜品，请核实后完成审核。"})
                        return
                    data, progress = prepare_record(ROOT, row, body["state"], restaurant_version(row))
                    extras = {"dish-review-progress.json": data}
                    if body["state"] == "pending":
                        intents = restaurant_storage.read_json(ROOT / "data/review-completion-intents.json") or {}
                        if intents.pop(review_match[1], None) is not None:
                            extras["review-completion-intents.json"] = intents
                    restaurant_storage.save_restaurants(ROOT, restaurants, extras)
                self.send_json(200, {"reviewProgress": progress})
                return
            if route == "/api/update":
                source = "live"
                warning = ""
                try:
                    videos = fetch_recent_videos()
                except BilibiliError as error:
                    # B 站常对服务器 IP 返回验证码；浏览器导入的公开投稿库仍可安全用于更新队列。
                    videos = read_discovered_videos()
                    if not videos:
                        self.send_json(502, {"error": str(error), "source": "failed"})
                        return
                    source = "cached"
                    warning = f"实时抓取失败，已使用本地候选缓存：{error}"
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    current = read_pending()
                    done = known_video_ids()
                    retained = {item["id"]: item for item in current["videos"] if item["id"] not in done}
                    unique = {item["id"]: item for item in videos if item["id"] not in done and "合集" not in item.get("title", "")}
                    additions = [item for key, item in unique.items() if key not in retained]
                    current["videos"] = additions + list(retained.values())
                    current["updatedAt"] = self.timestamp()
                    current["source"] = source
                    if source == "live":
                        current["lastLiveUpdateAt"] = current["updatedAt"]
                        write_json(ROOT / "data" / "recent-videos.json", videos)
                    write_json(ROOT / "data" / "pending-videos.json", current)
                self.send_json(200, {"added": len(additions), "total": len(current["videos"]), "scanned": len(videos), "source": source, "warning": warning})
                return

            job_route = re.fullmatch(r"/api/analysis-jobs/([0-9a-f]{32})/(cancel|resume)", route)
            if job_route:
                manager = job_manager_for()
                job_id, action = job_route.groups()
                if action == 'resume' and bulk_analysis_user_paused() and manager.jobs.get(job_id,{}).get('kind')=='dish-backfill':
                    self.send_json(409, {'error':'用户已暂停扩批，正在核查漏菜；恢复前不继续队列。'})
                    return
                result = manager.cancel(job_id) if action == "cancel" else manager.resume(job_id)
                self.send_json(200 if result else 404, result or {"error": "找不到可操作的分析任务。"})
                return

            dish_route = re.fullmatch(r"/api/restaurants/(BV[0-9A-Za-z]{10})/dishes", route)
            if dish_route:
                status, result = update_restaurant_dishes(dish_route.group(1), self.read_json())
                self.send_json(status, result)
                return

            frames_route = re.fullmatch(r"/api/analysis/(BV[0-9A-Za-z]{10})/frames", route)
            if frames_route:
                status, result = create_manual_frame_job(frames_route.group(1), self.read_json())
                self.send_json(status, result)
                return

            if route == "/api/analysis-model":
                body = self.read_json()
                model_path = str(body.get("whisperModelPath") or "").strip()
                from video_analyzer import analysis_capabilities, whisper_model_complete
                if model_path and not whisper_model_complete(model_path):
                    self.send_json(400, {"error": "模型文件夹不完整；请选择包含 model.bin、config.json、tokenizer.json 和词表文件的 Whisper 模型。"})
                    return
                config_path = ROOT / "data" / "analysis-config.json"
                with DATA_LOCK:
                    config = restaurant_storage.read_json(config_path) or {}
                    config["whisperModelPath"] = str(Path(model_path).expanduser().resolve()) if model_path else ""
                    backup_file(config_path)
                    write_json(config_path, config)
                    clear_analysis_capabilities_cache()
                self.send_json(200, analysis_capabilities_payload(ROOT, force=True))
                return

            if route == "/api/analysis-model/download":
                manager = job_manager_for()
                existing = next((job for job in manager.recent() if job.get("kind") == "whisper-download" and job.get("status") in {"queued", "running", "cancelling"}), None)
                if existing:
                    self.send_json(202, {"job": existing})
                    return
                job = manager.create_operation("whisper-download", lambda progress, event: prepare_whisper_model(ROOT, progress, event))
                self.send_json(202, {"job": job})
                return

            if route == "/api/analyze":
                body = self.read_json()
                if not body.get("video"):
                    self.send_json(400, {"error": "video is required"})
                    return
                errors = {}
                validate_video(body["video"], errors)
                if errors:
                    self.send_json(400, {"error": "视频信息无效", "fields": errors})
                    return
                if body["video"]["id"] in store_expansion.address_only_video_ids(ROOT):
                    self.send_json(409, {"error": "此视频属于新增店铺地址队列。"})
                    return
                video = {**body["video"], "forceAnalysis": body.get("force") is True}
                job = job_manager_for().create("single-video", [video])
                self.send_json(202, {"job": job})
                return

            if route == "/api/analyze-all":
                body = self.read_json()
                limit = max(1, min(int(body.get("limit", 3)), 100))
                offset = max(0, int(body.get("offset", 0)))
                pending = read_pending().get("videos", [])[offset:offset + limit]
                if not pending:
                    self.send_json(409, {"error": "当前没有待分析的视频。请先检查待确认列表，或重新获取 B 站投稿。"})
                    return
                for video in pending:
                    errors = {}
                    validate_video(video, errors)
                    if errors:
                        self.send_json(400, {"error": "待分析视频信息无效", "fields": errors})
                        return
                job = job_manager_for().create("pending-videos", pending)
                self.send_json(202, {"job": job})
                return

            if route == "/api/dishes/backfill":
                body = self.read_json()
                if bulk_analysis_user_paused():
                    self.send_json(409, {'error':'用户已暂停扩批，正在核查漏菜；其余店铺保持暂停。'})
                    return
                report = dish_backfill_report()
                videos = []
                discovered = {row.get("id"): row for row in read_discovered_videos() if row.get("id")}
                candidates = [row for row in report["restaurants"] if row["reviewState"] != "completed" and not row["analysisValid"] and row["status"] != "analyzing"]
                candidates.sort(key=lambda row: (-int(row.get("staleCandidates", 0)), row["status"] != "failed", row["name"].casefold()))
                limit = max(1, min(int(body.get("limit", 3)), 3))
                for row in candidates[:limit]:
                    video_id = row["id"]
                    source = discovered.get(video_id, {})
                    videos.append({
                        "id": video_id, "title": row.get("title", ""),
                        "cover": source.get("cover") or row.get("cover", ""),
                        "url": row.get("videoUrl") or f"https://www.bilibili.com/video/{video_id}/",
                    })
                if not videos:
                    self.send_json(409, {"error": "当前没有需要自动分析的店铺；请在列表中核对已有菜品或标记暂无足够证据。"})
                    return
                job = job_manager_for().create("dish-backfill", videos)
                self.send_json(202, {"job": job, "target": len(videos)})
                return

            if route == "/api/confirm":
                body = self.read_json()
                status, result = confirm_restaurant(body)
                self.send_json(status, result)
                return

            self.send_json(404, {"error": "Not found"})
        except (ValueError, TypeError) as error:
            self.send_json(400, {"error": "请求格式或字段无效"})
        except Exception as error:
            status = 502 if "Bilibili" in str(error) else 500
            self.send_json(status, {"error": str(error)})

    def do_GET(self):
        if not self.local_host():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/api/visitor/stores":
            try:
                payload = visitor_payload(ROOT)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Food-Map-Version", APP_VERSION)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, ValueError, KeyError, RuntimeError):
                self.send_json(503, {"error": "店铺资料暂时无法读取"})
            return
        if path == "/api/store-expansion":
            try:
                jobs = expansion_manager().recent()
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    snapshot = store_expansion.snapshot(ROOT, jobs[0] if jobs else None)
                self.send_json(200, snapshot)
            except (OSError, ValueError, KeyError):
                self.send_json(500, {"error": "地址扩充清单暂不可读"})
            return
        expansion_video = re.fullmatch(r"/api/store-expansion/videos/(BV[0-9A-Za-z]{10})", path)
        if expansion_video:
            row = store_expansion.video_detail(ROOT, expansion_video[1])
            self.send_json(200, row) if row else self.send_json(404, {"error": "找不到该视频"})
            return
        overall_match = re.fullmatch(r"/api/restaurants/(BV[A-Za-z0-9]{10})/overall-review(?:/media/(audio|video))?", path)
        if overall_match:
            try:
                if overall_match[2]:
                    overall_reviews.stream_media(self, ROOT, overall_match[1], overall_match[2])
                else:
                    with DATA_LOCK:
                        restaurant_storage.recover(ROOT)
                        review = overall_reviews.get_review(ROOT, overall_match[1])
                    self.send_json(200, review)
            except overall_reviews.ReviewError as error:
                self.send_json(error.status, {"error": str(error), "fields": error.fields})
            except (OSError, ValueError, KeyError) as error:
                self.send_json(500, {"error": "Overall-review source unavailable"})
            return
        if path == "/data/pending-videos.json":
            try:
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    pending = read_pending()
                self.send_json(200, pending)
            except (OSError, ValueError, KeyError):
                self.send_json(500, {"error": "待确认视频清单暂不可读"})
            return
        if path == "/data/restaurants.json":
            try:
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    rows = restaurant_storage.read_json(ROOT / "data/restaurants.json") or []
                    decorated = overall_reviews.decorate_restaurants(ROOT, rows)
                self.send_json(200, [with_projected_point(row) for row in decorated])
            except (OSError, ValueError, KeyError):
                self.send_json(500, {"error": "Overall-review source unavailable"})
            return
        dishes_match = re.fullmatch(r"/api/restaurants/(BV[A-Za-z0-9]{10})/dishes", path)
        if dishes_match:
            try:
                with DATA_LOCK:
                    restaurant_storage.recover(ROOT)
                    rows = restaurant_storage.read_json(ROOT / "data/restaurants.json") or []
                    row = next((r for r in rows if r.get("sourceVideoId") == dishes_match[1]), None)
            except (OSError, ValueError, RuntimeError):
                self.send_json(503, {"error": "门店资料暂不可读，请稍后重试。"})
                return
            if row is None:
                self.send_json(404, {"error": "地图中找不到此视频对应的店铺。"})
            else:
                self.send_json(200, {"restaurant": row, "restaurantVersion": restaurant_version(row)})
            return
        if path == "/api/health":
            self.send_json(200, {"ok": True, "appVersion": APP_VERSION, "port": self.server.server_address[1], "analysisApi": True,
                                 "workspaceId": hashlib.sha256(str(ROOT.resolve()).lower().encode("utf-8")).hexdigest()})
            return
        if path == "/api/analysis-capabilities":
            self.send_json(200, analysis_capabilities_payload(ROOT))
            return
        if path == "/api/bilibili/auth-status":
            self.send_json(200, bilibili_auth_status_cached(force="refresh=1" in parsed.query))
            return
        if path == "/api/analysis-jobs":
            self.send_json(200, {"jobs": job_manager_for().recent()})
            return
        job_match = re.fullmatch(r"/api/analysis-jobs/([0-9a-f]{32})", path)
        if job_match:
            job = job_manager_for().get(job_match.group(1))
            self.send_json(200 if job else 404, job or {"error": "找不到分析任务。"})
            return
        if path == "/api/dishes/backfill":
            self.send_json(200, dish_backfill_report())
            return
        picked_match = re.fullmatch(r"/api/dishes/picked/(BV[0-9A-Za-z]+)", path)
        if picked_match:
            self.send_json(200, picked_dishes_payload(picked_match.group(1)))
            return
        diagnostic_match = re.fullmatch(r"/api/analysis/(BV[0-9A-Za-z]{10})/diagnostics", path)
        if diagnostic_match:
            status, payload = analysis_diagnostics(diagnostic_match.group(1))
            self.send_json(status, payload)
            return
        asset_match = re.fullmatch(r"/api/analysis-assets/(BV[0-9A-Za-z]+)", path)
        if asset_match:
            status, payload = analysis_assets_report(asset_match.group(1))
            self.send_json(status, payload)
            return
        if path == "/api/discovered-videos":
            self.send_json(200, {"videos": read_discovered_videos()})
            return
        if path == "/api/import-discovered":
            self.send_json(405, {"error": "请使用 POST 导入投稿"})
            return
        if path == "/":
            path = "/index.html"
        target = (ROOT / path.lstrip("/")).resolve()
        if not is_within_root(target) or not static_file_allowed(target.relative_to(ROOT)) or not target.is_file():
            self.send_error(404)
            return
        content = target.read_bytes()
        content_type = mimetypes.guess_type(target)[0] or "application/octet-stream"
        if target.suffix in {".html", ".css", ".js", ".json", ".svg"}:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    @staticmethod
    def timestamp():
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()


class FoodMapServer(ThreadingHTTPServer):
    """本地服务要同时应付浏览器一次发出的几十个请求（脚本、封面图、接口）。

    ThreadingHTTPServer 默认 request_queue_size 只有 5，超出就直接拒连
    （浏览器里表现为 ERR_CONNECTION_REFUSED、图片裂开、脚本没加载导致页面空白）。
    本地单用户场景放大队列是没有代价的，顺手把线程设成守护线程便于退出。
    """

    daemon_threads = True
    request_queue_size = 128


def start_server():
    port = int(os.environ.get("FOOD_MAP_PORT", "4174"))
    server = FoodMapServer(("127.0.0.1", port), FoodMapHandler)
    print(f"Food map: http://127.0.0.1:{port}")
    # 分析依赖是装在“跑启动器那个 Python”里的：换解释器启动（例如某个自带 Python）
    # 会让界面上的语音/OCR/视频状态整排变红，看着像坏了，其实只是缺包。
    # 这里在启动时点名，省得下次又把它当成回归。
    capabilities = analysis_capabilities_payload()
    missing = [
        label
        for key, label in (("speech", "语音(faster-whisper)"), ("ocr", "画面字幕(rapidocr)"), ("video", "视频处理(ffmpeg)"))
        if not capabilities.get(key, {}).get("ready")
    ]
    if missing:
        print(
            f"警告: 当前 Python 缺少 {'、'.join(missing)}；界面会显示为未就绪。"
            f"请用启动器（py -3）启动，或在该解释器里安装 requirements-media.txt。"
        )
        print(f"      当前解释器: {sys.executable}")
    server.serve_forever()



if __name__ == "__main__":
    with restaurant_storage.write_session(ROOT):
        recover_confirmed_dish_updates()
        start_server()
