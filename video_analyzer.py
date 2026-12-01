"""B 站探店视频的本地分析流水线。

把网页元数据、音频转写和关键帧整理成“待确认”结果。它不会自动把结果写入
restaurants.json；媒体模型和 OCR 都是可选依赖，缺少时仍会返回标题/封面。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen
from analysis_jobs import AnalysisCancelled, AnalysisJobManager
from bilibili_client import BilibiliError, auth_headers, get_cookie, sign_params

try:
    import requests
except ImportError:
    requests = None


def fetch_html(url: str) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Referer": "https://space.bilibili.com/544336675/upload/video",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    headers.update(auth_headers(url))
    if requests is not None:
        session = requests.Session()
        session.trust_env = False
        try:
            response = session.get(url, headers=headers, timeout=30)
            response.raise_for_status()
            return response.text
        except Exception:
            # 某些网络环境只允许走系统代理，再尝试一次；调用方会把最终错误放进待确认提示。
            response = requests.get(url, headers=headers, timeout=30)
            response.raise_for_status()
            return response.text
    request = Request(url, headers=headers)
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def meta(content: str, key: str, attribute: str = "property") -> str:
    pattern = rf'<meta[^>]+{attribute}=["\']{re.escape(key)}["\'][^>]+content=["\']([^"\']*)["\']'
    match = re.search(pattern, content, re.I)
    return html.unescape(match.group(1)).strip() if match else ""


CITY_PROVINCE = {
    "济宁": "山东", "许昌": "河南", "北京": "北京", "三亚": "海南", "玉林": "广西",
    "曼谷": "海外", "湛江": "广东", "香港": "香港", "沈阳": "辽宁", "晋城": "山西",
    "新乡": "河南", "漳州": "福建", "毕节": "贵州", "泰州": "江苏", "清远": "广东",
    "博白": "广西", "海口": "海南", "广州": "广东", "上海": "上海", "天津": "天津",
    "顺德": "广东", "赤峰": "内蒙古", "首尔": "海外", "釜山": "海外",
}

ANALYSIS_VERSION = "2026-10-27-v59-verbatim-name-recall"
_SUBTITLE_CACHE = {}
SUBTITLE_RULE_VERSION = 2
_SUBTITLE_NAV_CACHE = {"expires": 0.0, "data": None, "session": None}
_WHISPER_MODELS = {}
_OCR_ENGINE = None


def load_region_aliases(root: Path | None = None) -> dict:
    path = (root or Path(__file__).resolve().parent) / "data" / "regions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data.get("aliases", {}) if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def title_fields(title: str, root: Path | None = None) -> dict:
    clean = re.sub(r"\s+", " ", title or "").strip()
    # B 站标题里常见“¥*446”“¥*300+”这种写法；星号表示标题作者
    # 对数字做了模糊处理，仍可作为候选总价，但不把“¥1瓶8+1”误当成 1 元。
    price = re.search(r"¥\s*\*?\s*([0-9]+(?:\.[0-9]+)?)(?!\s*瓶)", clean)
    before_price = clean.split("¥", 1)[0].strip()
    title_prefix = re.sub(r"^(?:广西|中国大陆)[.·]?", "", before_price).strip()
    first = re.split(r"[.·]", title_prefix, maxsplit=1)[0].strip()
    aliases = load_region_aliases(root)
    location_token = first if first in aliases else next((item for item in aliases if title_prefix.startswith(item)), "")
    locations = aliases.get(location_token, []) if location_token else []
    locations = locations if isinstance(locations, list) else [locations]
    provinces = {item.get("province", "") for item in locations if isinstance(item, dict) and item.get("province")}
    city_names = {item.get("city", "") for item in locations if isinstance(item, dict)}
    province = next(iter(provinces)) if len(provinces) == 1 else ""
    city = next(iter(city_names)) if len(city_names) == 1 else ""
    name = title_prefix
    name = re.sub(r"^[^.·]+[.·]", "", name)
    name = re.sub(r"厨子探店$", "", name).strip() or before_price
    return {
        "name": name,
        "province": province,
        "city": city,
        "totalSpendCandidate": float(price.group(1)) if price else None,
        "confidence": {"name": "title", "city": "title" if city else "none", "price": "title" if price else "none"},
        "locationEvidence": title_prefix[:80] if province or city else "",
    }


def frame_index_for_time(frame_paths: list[str], stamp: float | None) -> int:
    if not frame_paths or stamp is None:
        return 0
    timed = []
    for index, path in enumerate(frame_paths):
        match = re.search(r"frame-(\d+)", Path(path).stem)
        if not match:
            timed.append((0.0, index))
        elif len(match.group(1)) >= 6:
            timed.append(((int(match.group(1)) - 1) * 3.0, index))
        else:
            timed.append((max(0.0, (int(match.group(1)) - 1) * 45.0), index))
    return min(timed, key=lambda entry: abs(entry[0] - float(stamp)))[1]


def check_cancelled(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AnalysisCancelled("已按要求停止；此前完成步骤已保留。")


def title_store_candidate(title: str, fields: dict) -> dict | None:
    """从“城市.店名/菜名”标题中提取最可靠的店名候选。"""
    name = str(fields.get("name") or "").strip()
    city = str(fields.get("city") or "").strip()
    if not name or name == city or re.search(r"合集|一天|欢迎|简历|厨子探店|偶遇粉丝|网红店|精致中登", name):
        return None
    # “许昌.饸饹面”“漳州.鸭肝”这类标题是菜名，不是店名；只有带店铺
    # 后缀或不明显像菜名的标题才进入店铺候选。
    dish_like = any(re.fullmatch(pattern, normalize_recognition(name), re.I) for _, pattern in DISH_PATTERNS) if "DISH_PATTERNS" in globals() else False
    dish_suffix = bool(re.search(r"面|粉|饭|汤|肝|鸡|鸭|羊|牛|肉|鱼|饼|包|烧|炒|火锅$", name))
    # 只有短的纯菜名（鸭肝、鸡饭、沙虫、饸饹面等）排除；
    # “达达炒鸡”“凉亭水蒸鸡”这类带专名修饰的标题仍保留为店名候选。
    if dish_like or (dish_suffix and len(name) <= 3) and not re.search(r"餐|馆|店|楼|轩|酒家|饭庄|公司|大厦|居", name):
        return None
    return {
        "name": name,
        "sourceTime": None,
        "image": "",
        "evidence": [f"视频标题：{title}"],
        "confidence": "title",
        "quality": 1.0,
        "source": "title",
    }


def importable(name: str) -> bool:
    try:
        __import__(name)
        return True
    except ImportError:
        return False


def parse_vtt(path: Path) -> str:
    lines = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or "-->" in line or line.upper() == "WEBVTT" or line.isdigit():
            continue
        clean = re.sub(r"<[^>]+>", "", line)
        if not lines or lines[-1] != clean:
            lines.append(clean)
    return " ".join(lines)


def playinfo(content: str) -> dict:
    start = content.find("window.__playinfo__=")
    if start < 0:
        return {}
    start += len("window.__playinfo__=")
    end = content.find("</script>", start)
    if end < 0:
        return {}
    try:
        return json.loads(content[start:end].rstrip(";"))
    except json.JSONDecodeError:
        return {}


def _video_bvid(content: str = "", video_url: str = "") -> str:
    match = re.search(r"(BV[0-9A-Za-z]+)", video_url or "") or re.search(r"(BV[0-9A-Za-z]+)", content or "")
    return match.group(1) if match else ""


def _subtitle_time(value, default=None):
    try:
        number = float(value)
        return number if number >= 0 else default
    except (TypeError, ValueError):
        return default


def parse_vtt_cues(content: str) -> list[dict]:
    """Parse WebVTT cues while preserving timing for evidence screenshots."""
    cues = []
    lines = str(content or "").replace("\r", "").split("\n")
    index = 0
    time_re = re.compile(
        r"(?P<start>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*"
        r"(?P<end>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})"
    )

    def seconds(value: str) -> float:
        parts = value.replace(",", ".").split(":")
        if len(parts) == 2:
            minutes, rest = parts
            return float(minutes) * 60 + float(rest)
        hours, minutes, rest = parts
        return float(hours) * 3600 + float(minutes) * 60 + float(rest)

    while index < len(lines):
        match = time_re.search(lines[index].strip())
        if not match:
            index += 1
            continue
        text_lines = []
        index += 1
        while index < len(lines) and lines[index].strip():
            text_lines.append(re.sub(r"<[^>]+>", "", lines[index].strip()))
            index += 1
        text = re.sub(r"\s+", " ", " ".join(text_lines)).strip()
        if text:
            cues.append({
                "start": round(seconds(match.group("start")), 3),
                "end": round(seconds(match.group("end")), 3),
                "text": text[:1000],
            })
        index += 1
    return cues


def parse_subtitle_payload(payload) -> list[dict]:
    """Parse Bilibili JSON subtitles and normalize them to timed cues."""
    if isinstance(payload, str):
        return parse_vtt_cues(payload)
    if not isinstance(payload, dict):
        return []
    body = payload.get("body")
    if not isinstance(body, list):
        data = payload.get("data")
        body = data.get("body") if isinstance(data, dict) else None
    if not isinstance(body, list):
        return []
    cues = []
    for item in body:
        if not isinstance(item, dict):
            continue
        text = str(item.get("content") or item.get("text") or "").strip()
        start = _subtitle_time(item.get("from", item.get("start")))
        end = _subtitle_time(item.get("to", item.get("end")), start)
        if text and start is not None:
            cues.append({"start": round(start, 3), "end": round(max(start, end or start), 3), "text": text[:1000]})
    return cues


def _subtitle_request(url: str, video_url: str = ""):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Referer": video_url or "https://www.bilibili.com/",
        "Accept": "application/json,text/vtt,text/plain,*/*",
    }
    host = urlparse(url).hostname or ""
    if host in {"api.bilibili.com", "www.bilibili.com", "space.bilibili.com"}:
        headers.update(auth_headers(url))
    elif urlparse(url).scheme != "https" or not host.endswith(".hdslb.com"):
        raise ValueError("字幕下载目标不是受信任的 B 站 CDN")
    if requests is not None:
        session = requests.Session()
        session.trust_env = False
        try:
            return session.get(url, headers=headers, timeout=30)
        except Exception:
            return requests.get(url, headers=headers, timeout=30)
    request = Request(url, headers=headers)
    return urlopen(request, timeout=30)


def _fetch_bilibili_subtitles_legacy(content: str, video_url: str, workdir: Path) -> dict:
    """Fetch public Bilibili subtitles without persisting Cookie or subtitle URLs."""
    result = {"status": "unavailable", "source": "", "language": "", "cues": [], "warnings": []}
    bvid = _video_bvid(content, video_url)
    cid = resolve_content_id(content, video_url)
    if not bvid or not cid:
        result["warnings"].append("页面没有找到 bvid 或 cid，无法读取 B 站字幕")
        return result
    try:
        endpoint = f"https://api.bilibili.com/x/player/v2?bvid={bvid}&cid={cid}"
        subtitle_list = []
        for attempt in range(3):
            response = _subtitle_request(endpoint, video_url)
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
                payload = response.json()
            else:
                with response:
                    payload = json.loads(response.read().decode("utf-8", errors="replace"))
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            if not isinstance(payload, dict) or payload.get("code", 0) != 0:
                raise ValueError("字幕接口未返回成功状态")
            if data.get("bvid") and data["bvid"] != bvid:
                raise ValueError("字幕响应 BV 号不匹配，已拒绝此轨道")
            if data.get("cid") and str(data["cid"]) != str(cid):
                raise ValueError("字幕响应分段编号不匹配，已拒绝此轨道")
            subtitle_data = data.get("subtitle", {}) if isinstance(data, dict) else {}
            raw_list = subtitle_data.get("list") or subtitle_data.get("subtitles") or [] if isinstance(subtitle_data, dict) else []
            subtitle_list = [item for item in raw_list if isinstance(item, dict) and item.get("subtitle_url")] if isinstance(raw_list, list) else []
            subtitle_list.sort(key=lambda item: (not str(item.get("lan", "")).lower().startswith(("zh", "ai-zh")), str(item.get("lan", ""))))
            if subtitle_list or attempt == 2:
                break
            time.sleep(0.2)
        if not subtitle_list:
            result["warnings"].append("B 站没有返回可读取的字幕轨道；将继续识别视频内烧录字幕。")
            return result
        selected = subtitle_list[0]
        subtitle_url = urljoin("https://www.bilibili.com/", str(selected.get("subtitle_url")))
        subtitle_response = _subtitle_request(subtitle_url, video_url)
        if hasattr(subtitle_response, "raise_for_status"):
            subtitle_response.raise_for_status()
            raw_bytes = getattr(subtitle_response, "content", None)
            raw = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else subtitle_response.text
        else:
            with subtitle_response:
                raw = subtitle_response.read().decode("utf-8", errors="replace")
        try:
            subtitle_payload = json.loads(raw)
            cues = parse_subtitle_payload(subtitle_payload)
        except json.JSONDecodeError:
            cues = parse_subtitle_payload(raw)
        if not cues:
            result["warnings"].append("B 站字幕轨道为空或格式无法识别")
            return result
        result.update({
            "status": "ok",
            "source": "bilibili-subtitle",
            "language": str(selected.get("lan_doc") or selected.get("lan") or "zh"),
            "sourceVideoId": bvid,
            "cid": str(cid),
            "cues": cues,
        })
        workdir.mkdir(parents=True, exist_ok=True)
        (workdir / "subtitle.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        result["status"] = "failed"
        result["warnings"].append(f"B 站字幕读取失败：{exc}")
    return result


def _subtitle_response_json(response):
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
        return response.json()
    with response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _is_chinese_track(lan: str) -> bool:
    return bool(re.fullmatch(r"(?:ai-)?zh(?:[-_][a-z0-9]+)*", str(lan or "").strip().lower()))


def subtitle_language_is_chinese(subtitle: dict) -> bool:
    code = subtitle.get("languageCode")
    if code:
        return _is_chinese_track(code)
    language = str(subtitle.get("language") or "")
    return _is_chinese_track(language) or language.startswith(("中文", "简体中文", "繁體中文"))


def subtitle_cache_policy() -> dict:
    try:
        auth_configured = bool(get_cookie())
    except BilibiliError:
        auth_configured = False
    return {"selectionVersion": SUBTITLE_RULE_VERSION, "authConfigured": auth_configured}


def subtitle_refresh_reason(subtitle: dict, policy: dict) -> str:
    previous = subtitle.get("cachePolicy") or {}
    status = subtitle.get("status")
    if status == "auth-required":
        return "auth-available" if policy["authConfigured"] else ""
    if subtitle.get("language") and status in {"ok", "unverified"} and not subtitle_language_is_chinese(subtitle):
        # This can be the best available track after a current-policy fetch. Retry
        # older selections or when credentials become available.
        if previous != policy:
            return "foreign-track"
    if not previous and status == "no-track" and policy["authConfigured"] and subtitle.get("loginState") != "valid":
        return "auth-available"
    if previous and previous.get("selectionVersion") != policy["selectionVersion"]:
        return "selection-changed"
    if status == "no-track" and previous and not previous.get("authConfigured") and policy["authConfigured"]:
        return "auth-available"
    return ""


def _subtitle_navigation(video_url, cookie_key):
    cached = dict(_SUBTITLE_NAV_CACHE)
    if cached["session"] == cookie_key and cached["expires"] > time.monotonic() and cached["data"] is not None:
        return cached["data"]
    url = "https://api.bilibili.com" + "/x/web-interface/nav"
    payload = _subtitle_response_json(_subtitle_request(url, video_url))
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict) and payload.get("code") == 0:
        _SUBTITLE_NAV_CACHE.update(expires=time.monotonic() + 60, data=data, session=cookie_key)
        return data
    return {"isLogin": False, "requestCode": payload.get("code") if isinstance(payload, dict) else None}


def _subtitle_rate_limited(error):
    code = getattr(getattr(error, "response", None), "status_code", None) or getattr(error, "code", None)
    return code in (412, 429)


def fetch_bilibili_subtitles(content: str, video_url: str, workdir: Path, *, cid_hint=None, save=True) -> dict:
    result = {"status": "unavailable", "reasonCode": "unknown", "source": "", "language": "", "cues": [],
              "warnings": [], "cachePolicy": subtitle_cache_policy()}
    bvid = _video_bvid(content, video_url)
    cid = str(cid_hint) if re.fullmatch(r"[0-9]+", str(cid_hint or "")) else resolve_content_id(content, video_url)
    if not bvid or not cid:
        result.update(status="invalid-payload", reasonCode="invalid-payload")
        result["warnings"].append("页面没有找到有效的视频编号，无法读取字幕。")
        return result
    try:
        cookie_key = hashlib.sha256(get_cookie().encode("utf-8")).hexdigest()
    except BilibiliError:
        cookie_key = "unavailable"
    cache_key = (bvid, str(cid), cookie_key, SUBTITLE_RULE_VERSION)
    cached = _SUBTITLE_CACHE.get(cache_key)
    if cached and cached["expires"] > time.monotonic():
        return dict(cached["result"])
    try:
        nav = _subtitle_navigation(video_url, cookie_key)
    except Exception as error:
        nav = {"isLogin": False, "requestCode": 412 if _subtitle_rate_limited(error) else None}
    if nav.get("requestCode") in (-352, -412, -509, 412, 429):
        result.update(status="rate-limited", reasonCode="rate-limited")
        result["warnings"].append("B 站暂时限制了字幕请求；已停止重复请求。")
        return result
    endpoints = []
    if isinstance(nav.get("wbi_img"), dict):
        try:
            signed = sign_params({"bvid": bvid, "cid": cid}, nav["wbi_img"])
        except BilibiliError:
            pass
        else:
            endpoints.append("https://api.bilibili.com" + "/x/player/wbi/v2?" + urlencode(signed))
    endpoints.append("https://api.bilibili.com" + f"/x/player/v2?bvid={bvid}&cid={cid}")
    tracks, need_login, limited, bad_payload, network_error = [], False, False, False, False

    for endpoint in endpoints:
        try:
            payload = _subtitle_response_json(_subtitle_request(endpoint, video_url))
            if not isinstance(payload, dict):
                bad_payload = True
                continue
            code = payload.get("code")
            if code in (-352, -412, -509):
                limited = True
                break
            if code in (-101, -111):
                continue
            if code != 0:
                bad_payload = True
                continue
            data = payload.get("data") or {}
            if (data.get("bvid") and data["bvid"] != bvid) or (data.get("cid") and str(data["cid"]) != str(cid)):
                bad_payload = True
                continue
            need_login = need_login or bool(data.get("need_login_subtitle"))
            sub = data.get("subtitle") or {}
            values = sub.get("subtitles") or sub.get("list") or []
            tracks = [item for item in values if isinstance(item, dict) and item.get("subtitle_url")] if isinstance(values, list) else []
            if tracks:
                # 排序：中文轨优先（含 ai-zh），其次非 AI 轨，最后按语言名。
                # 旧写法 `not lan.startswith("zh")` 会把 ai-zh 判为非中文，
                # 导致 ai-zh 与 ai-ar 等同时排到后面、再按字母序选中 ai-ar（阿拉伯语）。
                tracks.sort(key=lambda item: (
                    not _is_chinese_track(str(item.get("lan", ""))),
                    bool(item.get("ai_type") or str(item.get("lan", "")).lower().startswith("ai-")),
                    str(item.get("lan", "")),
                ))
                break
        except Exception as exc:
            if _subtitle_rate_limited(exc):
                limited = True
                break
            network_error = True
    result.update(sourceVideoId=bvid, cid=str(cid), loginState="valid" if nav.get("isLogin") else "invalid-or-unknown")
    if limited:
        result.update(status="rate-limited", reasonCode="rate-limited")
        result["warnings"].append("B 站暂时限制了字幕请求；已停止重复请求。")
        return result
    if not tracks:
        if need_login or not nav.get("isLogin"):
            result.update(status="auth-required", reasonCode="auth-required")
            result["warnings"].append("B 站登录状态无效或字幕需要登录；请在本机更新 Cookie 后重试。")
        elif network_error:
            result.update(status="network-error", reasonCode="network-error")
            result["warnings"].append("连接 B 站字幕接口失败；仍会继续识别烧录字幕。")
        elif bad_payload:
            result.update(status="invalid-payload", reasonCode="invalid-payload")
            result["warnings"].append("B 站字幕接口返回格式无效；仍会继续识别烧录字幕。")
        else:
            result.update(status="no-track", reasonCode="no-track")
            result["warnings"].append("B 站没有提供可下载字幕轨道；仍会继续识别烧录字幕。")
            _SUBTITLE_CACHE[cache_key] = {"expires": time.monotonic() + 21600, "result": dict(result)}
        return result


    selected = tracks[0]
    try:
        subtitle_url = urljoin("https://" + "www.bilibili.com/", str(selected.get("subtitle_url")))
        response = _subtitle_request(subtitle_url, video_url)
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
            raw_bytes = getattr(response, "content", None)
            raw = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else response.text
        else:
            with response:
                raw = response.read().decode("utf-8", errors="replace")
        try:
            cues = parse_subtitle_payload(json.loads(raw))
        except json.JSONDecodeError:
            cues = parse_subtitle_payload(raw)
        if not cues:
            result.update(status="invalid-payload", reasonCode="invalid-payload")
            result["warnings"].append("字幕轨道为空或格式无法识别；仍会继续识别烧录字幕。")
            return result
        result.update(status="ok", reasonCode="", source="bilibili-subtitle",
                      language=str(selected.get("lan_doc") or selected.get("lan") or ""),
                      languageCode=str(selected.get("lan") or ""), cues=cues)
        if save:
            AnalysisJobManager._write(workdir / "subtitle.json", result)
    except Exception as error:
        if _subtitle_rate_limited(error):
            result.update(status="rate-limited", reasonCode="rate-limited")
            result["warnings"].append("B 站暂时限制了字幕请求；已停止重复请求。")
        else:
            result.update(status="network-error", reasonCode="network-error")
            result["warnings"].append("下载字幕内容失败；仍会继续识别烧录字幕。")
    return result


def media_streams(content: str, video_url: str = "") -> dict:
    data = playinfo(content).get("data", {})
    dash = data.get("dash", {})
    videos = dash.get("video") or []
    audios = dash.get("audio") or []
    # B 站新版页面经常不再内嵌 __playinfo__。用公开 playurl 接口补取
    # DASH 地址，避免只能拿到封面而无法读取语音和上菜画面。
    if not videos or not audios or any(not item.get("width") or not item.get("height") for item in videos):
        bvid = (re.search(r"/(BV[0-9A-Za-z]+)", video_url or "") or re.search(r"(BV[0-9A-Za-z]+)", content)).group(1) if (re.search(r"/(BV[0-9A-Za-z]+)", video_url or "") or re.search(r"(BV[0-9A-Za-z]+)", content)) else ""
        cid = resolve_content_id(content, video_url)
        if bvid and cid:
            endpoint = f"https://api.bilibili.com/x/player/playurl?fnval=16&fnver=0&fourk=1&bvid={bvid}&cid={cid}"
            try:
                headers = auth_headers(endpoint)
                if requests is not None:
                    session = requests.Session()
                    session.trust_env = False
                    response = session.get(endpoint, headers=headers, timeout=30)
                    response.raise_for_status()
                    payload = response.json()
                else:
                    request = Request(endpoint, headers=headers)
                    with urlopen(request, timeout=30) as response:
                        payload = json.loads(response.read().decode("utf-8", errors="replace"))
                api_data = payload.get("data", {}) if isinstance(payload, dict) else {}
                api_dash = api_data.get("dash", {})
                videos = api_dash.get("video") or videos
                audios = api_dash.get("audio") or audios
            except Exception:
                pass
    def video_rank(item):
        width, height = int(item.get("width") or 0), int(item.get("height") or 0)
        short_edge = min(width, height)
        codec = str(item.get("codecs") or "").lower()
        # Prefer a readable AVC stream when resolutions tie; prefer the best
        # available short edge and cap the local source at 1440p.
        return (min(short_edge, 1440), "avc" in codec or "h264" in codec, int(item.get("id") or 0), int(item.get("bandwidth") or 0))
    video = max(videos, key=video_rank) if videos else {}
    audio = sorted(audios, key=lambda item: item.get("bandwidth", 10**9))[0] if audios else {}
    return {
        "videoUrl": video.get("baseUrl") or video.get("base_url") or "",
        "audioUrl": audio.get("baseUrl") or audio.get("base_url") or "",
        "videoBackupUrls": video.get("backupUrl") or video.get("backup_url") or [],
        "audioBackupUrls": audio.get("backupUrl") or audio.get("backup_url") or [],
        "videoId": video.get("id"), "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0), "codec": str(video.get("codecs") or ""),
        "cid": str(video.get("cid") or content_id(content) or resolve_content_id(content, video_url) or ""),
    }


def media_urls(content: str, video_url: str = "") -> tuple[str, str]:
    streams = media_streams(content, video_url)
    return streams["videoUrl"], streams["audioUrl"]


def should_upgrade_video(streams: dict, local_video_info: dict | None) -> bool:
    if not streams.get("videoUrl") or not local_video_info:
        return False
    requested_short_edge = min(int(streams.get("width") or 0), int(streams.get("height") or 0))
    local_short_edge = min(int(local_video_info.get("width") or 0), int(local_video_info.get("height") or 0))
    return requested_short_edge > local_short_edge + 100


def content_id(content: str) -> str:
    data = playinfo(content).get("data", {})
    for value in (data.get("cid"), data.get("dash", {}).get("video", [{}])[0].get("cid")):
        if value:
            return str(value)
    # 页面结构会在不同视频/地区返回不同的空格和转义形式；index_range 不是 cid，不能拿来请求弹幕。
    match = re.search(r"[\"']cid[\"']\s*:\s*(\d+)", content)
    return match.group(1) if match else ""


def resolve_content_id(content: str, video_url: str = "") -> str:
    """Get the first page cid, including when the modern page omits it."""
    cid = content_id(content)
    if cid:
        return cid
    bvid = _video_bvid(content, video_url)
    if not bvid:
        return ""
    try:
        endpoint = f"https://api.bilibili.com/x/player/pagelist?bvid={bvid}"
        response = _subtitle_request(endpoint, video_url)
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
            payload = response.json()
        else:
            with response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        pages = (payload.get("data") if isinstance(payload, dict) else None) or []
        if isinstance(pages, list):
            first = next((item for item in pages if isinstance(item, dict) and item.get("cid")), None)
            if first:
                return str(first["cid"])
    except Exception:
        pass
    return ""


def fetch_danmaku(content: str, video_url: str, workdir: Path) -> dict:
    """读取 B 站公开弹幕；弹幕经常包含菜单名、价格和店名补充信息。"""
    result = {"status": "not-run", "comments": [], "text": "", "warnings": []}
    cid = resolve_content_id(content, video_url)
    if not cid:
        result["warnings"].append("页面没有找到视频 cid，无法读取弹幕")
        return result
    xml_path = workdir / "danmaku.xml"
    try:
        if not xml_path.exists():
            endpoint = f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}"
            headers = {"User-Agent": "Mozilla/5.0", "Referer": video_url or "https://www.bilibili.com/"}
            if requests is not None:
                # 当前桌面环境的系统代理不可用时，直连 B 站 API；失败后仍返回语音结果。
                session = requests.Session()
                session.trust_env = False
                response = session.get(endpoint, headers=headers, timeout=30)
                response.raise_for_status()
                xml_path.write_bytes(response.content)
            else:
                request = Request(endpoint, headers=headers)
                with urlopen(request, timeout=30) as response:
                    xml_path.write_bytes(response.read())
        root = ET.parse(xml_path).getroot()
        comments = []
        for node in root.findall("d"):
            text = (node.text or "").strip()
            if not text:
                continue
            parts = (node.get("p") or "").split(",")
            try:
                seconds = float(parts[0]) if parts else None
            except ValueError:
                seconds = None
            comments.append({"time": seconds, "text": text})
        result.update({"status": "ok", "comments": comments, "text": "\n".join(item["text"] for item in comments)})
    except Exception as exc:
        result["status"] = "failed"
        result["warnings"].append(f"弹幕读取失败：{exc}")
    return result


def ffmpeg_path() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    if importable("imageio_ffmpeg"):
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
    return None


def inspect_video(path: Path, ffmpeg: str, decode_frame=False) -> dict | None:
    try:
        probe = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        details = probe.stderr or probe.stdout
        match = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})(?:\s|,|\[)", details)
        if not match:
            return None
        duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", details)
        duration = (int(duration_match.group(1)) * 3600 + int(duration_match.group(2)) * 60 + float(duration_match.group(3))) if duration_match else None
        if decode_frame:
            decoded = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-"], capture_output=True, timeout=90)
            if decoded.returncode:
                return None
        return {"width": int(match.group(1)), "height": int(match.group(2)), "duration": duration}
    except (OSError, subprocess.SubprocessError):
        return None


def download_url(url: str, path: Path, cancel_event=None, validator=None, diagnostic=None, backup_urls=None) -> bool:
    from media_download import download
    return download(url, path, cancel_event, validator, diagnostic, backup_urls)


def run_cancellable_process(command: list[str], timeout: float, cancel_event=None, stderr_handle=None) -> None:
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=stderr_handle if stderr_handle is not None else subprocess.DEVNULL)
    started = time.monotonic()
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            raise AnalysisCancelled("已按要求停止；此前生成的本地素材已保留。")
        if time.monotonic() - started > timeout:
            process.kill()
            process.wait(timeout=5)
            raise subprocess.TimeoutExpired(command, timeout)
        time.sleep(0.2)
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


def tesseract_path() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Tesseract-OCR" / "tesseract.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return None


def analysis_capabilities(root: Path | None = None) -> dict:
    root = root or Path(__file__).resolve().parent
    configured = {}
    try:
        configured = json.loads((root / "data" / "analysis-config.json").read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        pass
    model = os.environ.get("FOOD_MAP_WHISPER_MODEL") or configured.get("whisperModelPath") or str(root / "models" / "whisper-base")
    whisper_ready = importable("faster_whisper") and whisper_model_complete(model)
    ocr_dir = root / "models" / "rapidocr"
    try:
        import rapidocr
        ocr_installed = rapidocr is not None
    except ImportError:
        ocr_installed = False
    ocr_ready = ocr_installed and (ocr_dir / "ch_PP-OCRv4_det_mobile.onnx").is_file() and (ocr_dir / "ch_PP-OCRv4_rec_mobile.onnx").is_file()
    ffmpeg = ffmpeg_path()
    return {
        "subtitle": {"ready": True, "engine": "Bilibili CC subtitle", "message": "有字幕时优先读取 B 站字幕；字幕不可用时回退 OCR/Whisper"},
        "speech": {"ready": whisper_ready, "engine": "faster-whisper-base", "modelPath": str(Path(model).expanduser()), "message": "本地中文语音模型可用" if whisper_ready else "Whisper base 模型未配置；可在分析环境中选择本机模型文件夹"},
        "ocr": {"ready": ocr_ready, "engine": "RapidOCR PP-OCRv4", "installed": ocr_installed,
                "message": "本地中文画面识别可用" if ocr_ready else "中文 OCR 模型尚未准备；首次分析会从模型站点下载"},
        "video": {"ready": bool(ffmpeg), "engine": "FFmpeg", "message": "视频音频处理可用" if ffmpeg else "未找到 FFmpeg"},
    }


def whisper_model_complete(path: str | Path) -> bool:
    model = Path(path).expanduser()
    return (model / "model.bin").is_file() and (model / "config.json").is_file() and (model / "tokenizer.json").is_file() and any((model / name).is_file() for name in ("vocabulary.json", "vocabulary.txt"))


def model_fingerprint(path: Path) -> dict:
    files = []
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.json", "vocabulary.txt"):
        item = path / name
        try:
            stat = item.stat()
            files.append([name, stat.st_size, stat.st_mtime_ns])
        except OSError:
            pass
    return {"path": str(path.resolve()), "files": files}


# ── 分析指纹（分层）──────────────────────────────────────────────────────────
# 旧实现把「所有规则文件的 sha256 + 模型文件的 size/mtime」揉成一个字符串。
# 两个后果都是实测撞上的：
#   1) 模型文件被复制/解压/恢复备份、字节完全没变，mtime 变了 → 全库缓存 0/181 命中；
#   2) 改一句 tier 注释也会让 181 支全部变成「需重新分析」，而其实只需原地重定级。
# 所以拆成 5 个可归因的分区，并把模型改成内容摘要。见 CODEX_HANDOFF.md §9h。

FINGERPRINT_PART_NAMES = ("core", "extract", "tier", "models", "derived")
# derived 是派生结果（只吃缓存里的候选/字幕/帧时间），不进总指纹：规则改了只需重算。
CACHED_FINGERPRINT_PARTS = ("core", "extract", "tier", "models")

EXTRACT_RULE_FILES = ("dish_evidence.py", "dish_context.py", "dish_quality.py",
                      "dish_images.py", "dish_table.py")
TIER_RULE_FILES = ("dish_tier.py",)
DERIVED_RULE_FILES = ("dish_eat.py", "dish_note.py", "dish_pick.py", "dish_shot.py")

_DIGEST_CACHE: dict = {}


def file_digest(path: Path, sample: int = 1 << 20) -> str:
    """内容摘要：size + 首尾各 1 MB 的 sha256，不读 mtime。

    大模型文件全量哈希太慢（whisper 150 MB），首尾取样配合 size 已足以识别替换；
    小文件（规则 .py、config）直接全量。
    """
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    hit = _DIGEST_CACHE.get(key)
    if hit:
        return hit
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            digest.update(handle.read(sample))
            if stat.st_size > 2 * sample:
                handle.seek(stat.st_size - sample)
                digest.update(handle.read(sample))
    except OSError:
        return "unreadable"
    value = "%s:%d" % (digest.hexdigest()[:40], stat.st_size)
    if len(_DIGEST_CACHE) > 4096:
        _DIGEST_CACHE.clear()
    _DIGEST_CACHE[key] = value
    return value


def _part_digest(values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _rule_part(root: Path, names) -> str:
    return _part_digest({name: file_digest(root / name) for name in names})


def fingerprint_parts(root: Path) -> dict:
    """分区指纹：core / extract / tier / models / derived。"""
    root = Path(root)
    configured = {}
    try:
        configured = json.loads((root / "data" / "analysis-config.json").read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        pass
    whisper_path = Path(os.environ.get("FOOD_MAP_WHISPER_MODEL") or configured.get("whisperModelPath") or root / "models" / "whisper-base").expanduser()
    try:
        rapidocr_version = __import__("importlib.metadata", fromlist=["version"]).version("rapidocr")
    except Exception:
        rapidocr_version = "missing"
    models = {
        "whisper": {"path": str(whisper_path.resolve()) if whisper_path.exists() else str(whisper_path),
                    "files": {name: file_digest(whisper_path / name)
                              for name in ("model.bin", "config.json", "tokenizer.json",
                                           "vocabulary.json", "vocabulary.txt")
                              if (whisper_path / name).is_file()}},
        "ocr": {"files": {item.name: file_digest(item)
                          for item in sorted((root / "models" / "rapidocr").glob("*.onnx"))},
                "rapidocr": rapidocr_version},
        "image": {item.name: file_digest(item)
                  for item in sorted((root / "models" / "yunet").glob("*.onnx"))},
    }
    return {
        # core：要重跑就必须重新解码视频/重做 OCR 与语音的那一层
        "core": _part_digest({
            "analysisVersion": ANALYSIS_VERSION,
            "pipelineHash": __import__("pipeline_compatibility").pipeline_hash(Path(__file__)),
            "frameIntervalSeconds": 0.5,
        }),
        # extract：只吃缓存 OCR/字幕就能整段重抽行集
        "extract": _rule_part(root, EXTRACT_RULE_FILES),
        # tier：只重算层级字段，行集一行不动
        "tier": _rule_part(root, TIER_RULE_FILES),
        "models": _part_digest(models),
        "derived": _rule_part(root, DERIVED_RULE_FILES),
    }


def analysis_fingerprint(root: Path, parts: dict | None = None) -> str:
    parts = parts or fingerprint_parts(root)
    return _part_digest({name: parts.get(name, "") for name in CACHED_FINGERPRINT_PARTS})


def configure_ocr_cpu_runtime():
    """Bound each local model pool and let idle ONNX workers actually sleep.

    RapidOCR's pinned ORT adapter does not expose session-config entries through
    its YAML settings. Wrap its session factory once; keep models and all OCR
    geometry/recognition settings unchanged.
    """
    from rapidocr.inference_engine.onnxruntime.main import OrtInferSession
    if getattr(OrtInferSession, '_food_map_sleeping_pools', False):
        return
    original = OrtInferSession._init_sess_opts

    def sleeping_options(config):
        options = original(config)
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        options.add_session_config_entry('session.inter_op.allow_spinning', '0')
        return options

    OrtInferSession._init_sess_opts = staticmethod(sleeping_options)
    OrtInferSession._food_map_sleeping_pools = True


def run_ocr(frame_paths: list[str], workdir: Path, cancel_event=None, progress_callback=None, cache_name="ocr-result.json", frame_times=None) -> dict:
    global _OCR_ENGINE
    result = {"status": "no-input", "items": [], "warnings": [], "inputFrames": len(frame_paths), "processedFrames": 0, "textFrames": 0}
    if not frame_paths:
        result["warnings"].append("没有可读取的视频帧，未执行 OCR。")
        return result
    root = workdir.parent.parent
    model_files = [[path.name, path.stat().st_size, path.stat().st_mtime_ns] for path in sorted((root / "models/rapidocr").glob("*.onnx"))]
    frame_files = [[path, (root / path).stat().st_mtime_ns] for path in frame_paths if (root / path).is_file()]
    frame_key = hashlib.sha256(json.dumps(["caption-lines-v4-fullframe-2fps", model_files, frame_files, frame_times or {}], sort_keys=True).encode()).hexdigest()
    cache_path = workdir / cache_name
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("engine") == "rapidocr-ppocrv4" and cached.get("frameKey") == frame_key and cached.get("status") == "ok":
            return cached
    except (OSError, json.JSONDecodeError):
        pass
    try:
        if _OCR_ENGINE is None:
            from rapidocr import RapidOCR
            from rapidocr.utils.typings import ModelType, OCRVersion
            configure_ocr_cpu_runtime()
            model_root = workdir.parent.parent / "models" / "rapidocr"
            _OCR_ENGINE = RapidOCR(params={
                "Global.model_root_dir": str(model_root),
                "Det.ocr_version": OCRVersion.PPOCRV4, "Rec.ocr_version": OCRVersion.PPOCRV4,
                "Det.model_type": ModelType.MOBILE, "Rec.model_type": ModelType.MOBILE,
                "Cls.ocr_version": OCRVersion.PPOCRV4, "Cls.model_type": ModelType.MOBILE,
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            })
    except Exception as exc:
        result["status"] = "model-unavailable"
        result["warnings"].append(f"中文 OCR 模型初始化失败：{exc}")
        return result
    result["status"] = "ok"
    successful_frames = 0
    for index, relative in enumerate(frame_paths):
        check_cancelled(cancel_event)
        if progress_callback and index and index % 20 == 0:
            progress_callback("ocr", f"正在识别字幕：{index}/{len(frame_paths)} 帧")
        image = workdir.parent.parent / relative
        try:
            output = _OCR_ENGINE(str(image))
            lines = getattr(output, "txts", None) or []
            boxes = getattr(output, "boxes", None)
            boxes = boxes.tolist() if hasattr(boxes, "tolist") else boxes or []
            scores = getattr(output, "scores", None) or []
            captions = []
            for line_index, line in enumerate(lines):
                box = boxes[line_index] if line_index < len(boxes) else None
                score = float(scores[line_index]) if line_index < len(scores) else 0.0
                if box and score >= 0.5 and str(line).strip():
                    captions.append({"text": str(line).strip(), "score": score, "box": box})
            text = " ".join(str(line).strip() for line in lines if str(line).strip())
            if text:
                stamp = frame_times.get(relative) if isinstance(frame_times, dict) else None
                precise_time = re.search(r"time-(\d+)", Path(relative).stem)
                if stamp is None and precise_time:
                    stamp = int(precise_time.group(1)) / 1000
                if stamp is not None:
                    try:
                        stamp = float(stamp)
                        if not math.isfinite(stamp) or stamp < 0:
                            stamp = None
                    except (TypeError, ValueError):
                        stamp = None
                if stamp is None:
                    result["warnings"].append(f"帧缺少真实时间戳，未将其作为文字证据：{Path(relative).name}")
                    continue
                result["items"].append({"time": stamp, "image": relative, "text": text[:1000], "source": "ocr", "subtitleLines": captions})
                if captions:
                    result["textFrames"] += 1
            successful_frames += 1
        except Exception as exc:
            result["warnings"].append(f"关键帧 OCR 失败：{type(exc).__name__}")
            continue
    result["processedFrames"] = successful_frames
    if successful_frames != len(frame_paths):
        result["status"] = "partial" if successful_frames else "failed"
    if result["status"] == "ok":
        result.update({"engine": "rapidocr-ppocrv4", "frameKey": frame_key})
        cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def transcribe_timed(audio_path: Path, workdir: Path) -> tuple[str, str, list[str], list[dict]]:
    """转写并保留时间戳；时间戳用于从视频中截取对应菜品画面。"""
    timed_cache = workdir / "transcript-timed.json"
    root = workdir.parent.parent
    configured = {}
    try:
        configured = json.loads((root / "data" / "analysis-config.json").read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        pass
    model_path = os.environ.get("FOOD_MAP_WHISPER_MODEL") or configured.get("whisperModelPath") or str(root / "models" / "whisper-base")
    model_ready = whisper_model_complete(model_path)
    current_model = model_fingerprint(Path(model_path).expanduser())
    for saved, timed, engine in (
        (workdir / "transcript-base.txt", workdir / "transcript-base-timed.json", "whisper-base-zh-cached"),
        (workdir / "transcript.txt", workdir / "transcript-timed.json", "whisper-tiny-zh-cached"),
    ):
        if engine.startswith("whisper-base"):
            try:
                manifest = json.loads((workdir / "transcript-base-model.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if manifest != current_model:
                continue
        elif model_ready:
            continue
        if saved.exists():
            cached_text = saved.read_text(encoding="utf-8", errors="ignore").strip()
            if cached_text:
                segments = []
                if timed.exists():
                    try:
                        cached_segments = json.loads(timed.read_text(encoding="utf-8"))
                        if isinstance(cached_segments, list):
                            segments = cached_segments
                    except (OSError, json.JSONDecodeError):
                        pass
                return cached_text, engine, [], segments
    legacy_result = workdir.parent.parent / "analysis-results" / f"{workdir.name}.json"
    try:
        previous = json.loads(legacy_result.read_text(encoding="utf-8-sig"))
        previous_transcript = previous.get("transcript") or {}
        legacy_text = str(previous_transcript.get("text") or "").strip()
        legacy_engine = str(previous_transcript.get("engine") or "")
        fingerprint_matches = previous.get("analysisFingerprint") == analysis_fingerprint(root)
        if fingerprint_matches and legacy_text and legacy_engine not in {"whisper-failed", "whisper-model-missing", "missing-faster-whisper"}:
            segments = previous_transcript.get("segments") or []
            if not isinstance(segments, list):
                segments = []
            return legacy_text, f"cached-{legacy_engine or 'transcript'}", [], segments
    except (OSError, json.JSONDecodeError):
        pass
    if not importable("faster_whisper"):
        return "", "missing-faster-whisper", ["未安装 faster-whisper，跳过语音转写"], []
    from faster_whisper import WhisperModel

    if not whisper_model_complete(model_path):
        return "", "whisper-model-missing", ["Whisper base 本地模型未就绪；请选择包含 model.bin 的已下载模型文件夹后重试。"], []
    model_name = str(Path(model_path).expanduser().resolve())
    model_key = model_name + ":" + hashlib.sha256(json.dumps(current_model, sort_keys=True).encode("utf-8")).hexdigest()
    try:
        model = _WHISPER_MODELS.get(model_key)
        if model is None:
            model = WhisperModel(model_name, device="cpu", compute_type="int8")
            _WHISPER_MODELS[model_key] = model
        segments, _ = model.transcribe(
            str(audio_path),
            language="zh",
            vad_filter=True,
            beam_size=3,
            condition_on_previous_text=False,
            initial_prompt="这是中文探店视频，常见菜名包括夹饼、甏肉干饭、卷煎、面筋蛋、狮子头、煎包、鸡丝、炒鸡丁、豆腐脑、粉浆饭、毛肚、米线、肠粉、烧鹅、牛肉、羊肉。",
        )
        segments = list(segments)
        text = "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
        timed_segments = [
            {"start": round(float(segment.start), 3), "end": round(float(segment.end), 3), "text": segment.text.strip()}
            for segment in segments if segment.text and segment.text.strip()
        ]
        timed_cache.write_text(json.dumps(timed_segments, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (workdir / "transcript-base.txt").write_text(text + "\n", encoding="utf-8")
        (workdir / "transcript-base-timed.json").write_text(json.dumps(timed_segments, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (workdir / "transcript-base-model.json").write_text(json.dumps(current_model, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        return text, f"whisper-{Path(model_name).name or model_name}-zh", [], timed_segments
    except Exception as exc:
        return "", "whisper-failed", [f"Whisper 转写失败：{exc}"], []


def transcribe(audio_path: Path, workdir: Path) -> tuple[str, str, list[str]]:
    """兼容旧调用方的无时间戳转写接口。"""
    text, engine, warnings, _ = transcribe_timed(audio_path, workdir)
    return text, engine, warnings


DISH_PATTERNS = [
    # 菜单/弹幕里经常出现的完整菜名，放在泛词之前，避免只留下“炒饭/鸡/粉”。
    ("红烧澳洲和牛面肉", r"红烧澳洲和牛面肉|澳洲和牛面肉|牛面肉"),
    ("脆皮鸡", r"脆皮鸡"),
    ("红烧翅", r"红烧翅"),
    ("炸子鸡", r"炸子鸡"),
    ("蒸石斑鱼", r"蒸石斑鱼|石斑鱼"),
    ("仔姜皮蛋", r"仔姜皮蛋"),
    ("烟熏黑脚鸭", r"烟熏黑脚鸭|黑脚鸭"),
    ("蒜蓉粉丝扇贝", r"蒜蓉粉丝扇贝"),
    ("蟛蜞膏", r"蟛蜞膏|螃蜞膏|虾辣膏"),
    ("碗仔翅", r"碗仔翅|碗仔翅煲鸡"),
    ("上汤时蔬", r"上汤时蔬"),
    ("帝皇炒饭", r"帝皇炒饭"),
    ("锅气粉", r"锅气粉"),
    ("炸猪皮", r"炸猪皮"),
    ("猪尾巴", r"猪尾巴|猪尾"),
    ("鸽吞翅", r"鸽吞翅|鸽吞燕"),
    ("仙鹤神针", r"仙鹤神针"),
    ("豉油鸡", r"豉油鸡"),
    ("太爷鸡", r"太爷鸡"),
    ("马拉糕", r"马拉糕"),
    ("玉米发糕", r"玉米发糕|苞米面发糕"),
    ("芽菜炒饭", r"芽菜炒饭"),
    ("牛瘪饭", r"牛瘪饭|牛瘪拌饭"),
    ("银鱼炒鸡蛋", r"银鱼炒鸡蛋|银鱼炒鸡"),
    ("黑胡椒炒饭", r"黑胡椒炒饭|黑椒炒饭|咖哩系黑胡椒炒饭|咖喱系黑胡椒炒饭"),
    ("打抛饭", r"打抛饭|打抛"),
    ("花石羊肉汤", r"花石羊肉汤"),
    ("酸辣牛肉粉", r"酸辣牛肉粉"),
    ("杂炣", r"杂炣|杂克|杂烧"),
    ("大饼卷肉", r"大饼卷肉"),
    ("焖子", r"焖子"),
    ("凉粉", r"凉粉"),
    ("烧饼", r"烧饼"),
    ("炒蛋", r"炒蛋|忌廉滑蛋"),
    ("牛油多士", r"牛油多士|黄油多士|多士夹黄油"),
    ("多士", r"多士|吐司面包"),
    ("炖鸡蛋", r"炖鸡蛋|蒸鸡蛋羹|炖蛋"),
    ("菠萝包", r"菠萝包|菠萝油"),
    ("秧草包", r"秧草包|金花菜包|草头包"),
    ("五丁包", r"五丁包"),
    ("腰头包", r"腰头包"),
    ("蒜蓉粉丝", r"蒜蓉粉丝"),
    ("清远鸡", r"清远鸡"),
    ("宁阳夹饼", r"宁阳夹饼"),
    ("夹饼", r"夹饼"),
    ("甏肉干饭", r"甏肉干饭"),
    ("甏肉", r"甏肉"),
    ("卷煎", r"卷煎|豆皮夹肉"),
    ("面筋蛋", r"面筋蛋"),
    ("狮子头", r"狮子头"),
    ("羊肉煎包", r"羊肉煎包|羊肉包"),
    ("马村煎包", r"马村煎包"),
    ("麻辣鸡丝", r"麻辣鸡丝|玛丽鸡丝"),
    ("葡萄炒鸡丁", r"葡萄炒鸡丁|炒鸡丁"),
    ("银鱼炒鸡蛋", r"银鱼炒鸡蛋|银鱼炒鸡"),
    ("蟹肉炒饭", r"蟹肉炒饭|蟹肉炒米饭"),
    ("黑胡椒炒饭", r"黑胡椒炒饭|黑椒炒饭"),
    ("芒果糯米饭", r"芒果糯米饭"),
    ("冬阴功", r"冬阴功|冬荫功"),
    ("炒田螺", r"炒田螺"),
    ("变蛋", r"变蛋|松花蛋"),
    ("荷叶馍", r"荷叶馍"),
    ("火烧", r"火烧"),
    ("豆汁（豆浆）", r"豆汁|豆浆"),
    ("水发毛肚", r"水发毛肚"),
    ("土豆丝", r"土豆丝"),
    ("海带", r"海带"),
    ("豆皮", r"豆皮"),
    ("羊肉串", r"羊肉串|羊串"),
    ("豆腐脑", r"豆腐脑"),
    ("粉浆饭", r"粉浆饭"),
    ("肠粉", r"肠粉"),
    ("烧鹅", r"烧鹅"),
    ("叉烧", r"叉烧"),
    ("猪脚粉", r"猪脚粉"),
    ("牛肉粉", r"牛肉粉"),
    ("螺蛳粉", r"螺蛳粉|螺丝粉"),
    ("桂林米粉", r"桂林米粉"),
    ("老友粉", r"老友粉"),
    ("生料粉", r"生料粉"),
    ("卷粉", r"卷粉"),
    ("猪杂粉", r"猪杂粉"),
    ("鸡饭", r"鸡饭"),
    ("海南鸡饭", r"海南鸡饭"),
    ("酒焖鸡", r"酒焖鸡|酒焖的"),
    ("白切鸡", r"白切鸡"),
    ("猪杂", r"猪杂"),
    ("牛杂", r"牛杂"),
    ("牛棒骨", r"牛棒骨"),
    ("鸭腿", r"鸭腿"),
    ("鸭肝", r"鸭肝"),
    ("沙虫", r"沙虫"),
    ("炒鸡", r"炒鸡"),
    ("烧鸡", r"烧鸡"),
    ("包子", r"包子"),
    ("饸饹面", r"饸饹面"),
    ("杂炣", r"杂炣"),
    ("大肉面", r"大肉面"),
    ("烤鱼", r"烤鱼"),
    ("火锅", r"火锅"),
    ("涮羊肉", r"涮羊肉"),
    ("牛肉面", r"牛肉面"),
    ("拉面", r"拉面"),
    ("炒饭", r"炒饭"),
    ("炒面", r"炒面"),
    ("烧烤", r"烧烤"),
    ("烤串", r"烤串|羊串"),
    ("馄饨", r"馄饨|云吞"),
    ("锅贴", r"锅贴"),
    ("煎饺", r"煎饺"),
    ("油条", r"油条"),
    ("豆浆", r"豆浆"),
    ("辣汤", r"辣汤"),
    ("糁汤", r"糁汤|sa汤|sā汤"),
    ("甜沫", r"甜沫"),
    ("油茶", r"油茶"),
    ("胡辣汤", r"胡辣汤|胡辣糖"),
    ("牛羊肉汤", r"牛羊肉汤|牛肉汤|羊肉汤"),
    ("水煎包", r"水煎包|煎包"),
    ("烩面", r"烩面"),
    ("荆芥拌面", r"荆芥拌面|荆芥面"),
    ("水晶烧麦", r"水晶烧麦|水晶烧卖"),
    ("金包银", r"金包银"),
    ("拌鸭血", r"拌鸭血"),
    ("拌面", r"拌面"),
    ("烧麦", r"烧麦|烧卖"),
    ("鸭血", r"鸭血"),
    ("小鱼汤", r"小鱼汤"),
    ("排骨", r"排骨"),
    ("鲜肠", r"鲜肠|鲜腸"),
    ("炸货", r"炸货"),
    ("卤肉", r"卤肉"),
    ("鸭肉", r"鸭肉"),
    ("鸭架", r"鸭架"),
    ("鸭脖", r"鸭脖"),
    ("蒸鸡", r"蒸鸡"),
    ("鸡汤", r"鸡汤"),
    ("蒸饺", r"蒸饺"),
    ("凉菜", r"凉菜"),
]

# Whisper 在方言、多人对话和背景音乐中容易把菜名写成同音字。
# 这些替换只用于匹配候选，不覆盖原始转写证据，方便人工回看。
ASR_ALIASES = {
    "豆腐转": "豆腐脑", "豆腐砖": "豆腐脑", "豆腐抓": "豆腐脑", "豆腐钵": "豆腐脑",
    "煎锅": "煎包", "煎猫": "煎包", "羊肉煎锅": "羊肉煎包", "羊肉煎猫": "羊肉煎包",
    "炒低点": "炒鸡丁", "葡萄今天": "葡萄鸡丁", "麻辣鸡丝": "麻辣鸡丝", "胡辣糖": "胡辣汤",
    "鲜腸": "鲜肠", "鲜肠": "鲜肠",
    "粉线包": "煎包", "爆炷": "爆肚", "爆柱": "爆肚", "水发肚": "水发毛肚",
    # 小模型对口语化菜名和菜单词的常见同音误识别。
    "银鱼炒鸡": "银鱼炒鸡蛋", "银鱼炒鸡蛋": "银鱼炒鸡蛋",
    "东医蟹肉炒饭": "蟹肉炒饭", "东匠肉炒饭": "蟹肉炒饭",
    "咖哩系黑胡椒炒饭": "黑胡椒炒饭", "咖喱系黑胡椒炒饭": "黑胡椒炒饭",
    "老马迦合了面": "饸饹面", "老马迦合面": "饸饹面",
    "酒鸡": "酒焖鸡", "酒焖的": "酒焖鸡",
    "换鸭血": "拌鸭血",
    "蒜蓉粉": "蒜蓉粉丝", "蒜茸粉": "蒜蓉粉丝",
    "红烧翅鸡": "红烧翅", "葱起糕": "蟛蜞膏", "油再尝尝鸡": "碗仔翅",
    "澳洲牛奶豬丝": "澳洲牛奶公司", "澳洲牛奶猪丝": "澳洲牛奶公司",
    "澳洲澳洲牛奶": "澳洲牛奶公司",
    "老马迪合了面": "饸饹面", "老马迦合了面": "饸饹面",
}

GENERIC_DISH_RE = re.compile(
    r"(?P<name>[\u4e00-\u9fff]{1,8}(?:面|粉|饭|汤|包|饼|鸡|鸭|鱼|肉|虾|菜|锅|肠|粥|豆腐|烧|煎|酥|丸|糕|茶|奶|汁|卷|串|肚|螺|馍|麦|饺|贝|血))"
)
GENERIC_DISH_STOP = {
    "这个菜", "什么菜", "吃什么", "一个菜", "一碗米", "特别有名", "很多地方", "味道很",
    "然后有", "还是有", "这是个", "这个是", "那个是", "我们这", "本地人", "外地人",
    "朋友吃", "小朋友", "小孩菜", "滕州大肉", "葡萄鸡", "麻辣鸡", "我咱们", "吃个饭", "咱们装饭", "的豆腐", "豆腐", "羊串", "蒜蓉粉", "澳洲牛奶",
}
GENERIC_FOOD_HINT = re.compile(r"吃|点|来|一份|一碗|一盘|一串|一个|好吃|味道|口感|菜单|价格|元|块|推荐|菜")
GENERIC_DISH_BAD = re.compile(
    r"九十|港元|味道|上面|看你|有一点|餐厅|饭店|酒家|店铺|然后|开始|第一|第二|这个|那个|这道|这菜|我们|你|我|它|他|两个|三个|很多|特别|有些|今天|就是|因为|但是|赶紧|看起来|吃饭|吃了|一个菜|点了菜|点菜|翻点|边点|拍个|要吃个|有一个|其实|泰国有|好多菜|啥时候|时候|怎么|多少|外边|里面|看到|完饭|块烤|卖鲜|菜分|上菜|做菜|创意菜|山西菜|广东菜|印度菜|没见过|不会烧|前面几个|对于做菜|酒直接|老猫吃软饭|看来后面|什么点|对味蟹子|广西这边|江人都没见过"
)

# 这些词本身可以是菜名，但在探店语音里极易只是泛泛比较；没有“点/来/要/价格”
# 等直接证据时不进入地图详情，避免把评论里的泛词当成博主点过的菜。
GENERIC_DISH_CATEGORIES = {
    "火锅", "烧烤", "烤串", "烤鱼", "凉菜", "炒饭", "炒面", "拉面", "牛肉面",
    "牛肉", "鸭肉", "海带", "豆皮", "排骨", "鸡汤", "油条", "豆浆", "豆汁（豆浆）",
    "包子", "鸡饭", "烧鸡", "蒸鸡", "羊肉串", "馄饨", "牛杂", "猪杂", "炒鸡",
}

INGREDIENT_CONTEXT_RE = re.compile(
    r"加|放|撒|配|搭配|里面有|里面放|原料|食材|材料|切成|腌制|浇上|铺上|点缀|拌入|裹着|夹着|用的|做的时候|基础的"
 )
INGREDIENT_TERMS = {
    "蒜蓉", "蒜片", "葱花", "葱丝", "姜丝", "姜片", "香菜", "小米辣", "辣椒", "花生米",
    "芝麻", "粉丝", "鸡蛋", "蛋液", "土豆丝", "豆皮", "海带", "牛肉", "猪肉", "鸡肉",
    "鸭肉", "鱼肉", "虾仁", "酸菜", "豆芽", "木耳", "洋葱", "青椒", "红椒",
}

DISH_NAME_HARD_BAD = re.compile(r"油在尝尝|鸡鸡肉|鸭肉鸡|放胡椒粉|澳洲牛奶酥|鸽鸽肉|老马迦合|有一个煎|边点饭|拍个粉|翻点牛肉|有机会有牛鱼|外皮酥|待核对|变红肉鱼|剪了一个粉|共和三博粉|油再尝尝|蒸鸡价|澳洲牛奶公司")

GENERIC_DISH_PREFIX_BAD = re.compile(r"^(?:我|你|他|她|我们|然后|再来|来|吃|加|在|那|这|但|紧|还|就像|还不是|单纯的|老山东|刚|刚刚|就是|所以|觉得|看到|没有|没|要不要|来个|来一|要一|给我|把|一个|一种|那边|其实|翻点|拍个|边点|有一个)")

STORE_PATTERNS = [
    ("利民餐馆", r"利民餐馆"),
    ("小辫子", r"小辫子"),
    ("诚义酒家", r"诚义酒家"),
    ("芳袭人", r"芳袭人"),
    ("田野", r"田野"),
    ("瑞元亭", r"瑞元亭"),
    ("云海甏肉", r"云海甏肉"),
    ("马驿桥", r"马驿桥|马怡桥"),
    ("老寇记", r"老寇记"),
    ("红星家园", r"红星家园"),
    ("竹竿巷", r"竹竿巷"),
    ("运河城", r"运河城"),
    ("马村煎包", r"马村煎包"),
    ("济宁烤鱼博物馆", r"济宁烤鱼博物馆"),
]

LOCATION_PATTERNS = [
    ("车站西路", r"车站西路"),
    ("红星家园", r"红星家园"),
    ("运河城", r"运河城"),
    ("竹竿巷", r"竹竿巷"),
    ("局门口街", r"局门口街"),
    ("武胜桥街", r"武胜桥街"),
    ("税务街", r"税务街"),
    ("戴庄医院", r"戴庄医院"),
    ("黄淮宾馆", r"黄淮宾馆"),
    # 公开弹幕中反复出现的具体街巷/市场/地标；仍保留为“视频提到”候选，
    # 不把它们自动当作门牌地址。
    ("白庙后街", r"白庙后街"),
    ("姜庄街", r"姜庄街"),
    ("百加士街", r"百加士街"),
    ("东城市场", r"东城市场"),
    ("第一市场", r"第一市场"),
    ("大东海第一农贸市场", r"大东海第一农贸市场"),
    ("江滨路", r"江滨路"),
    ("美林街", r"美林街"),
    ("饮马江三路口", r"饮马江三路口"),
    ("博白街三路", r"博白街三路"),
    ("四小东山校区", r"四小东山校区|东山校区"),
    ("玉林北高速路口", r"玉林北高速路口|北高速路口"),
    ("北流市检察院", r"北流市检察院"),
    ("广南路", r"广南路"),
    ("西大街", r"西大街"),
    ("人民路", r"人民路"),
    ("古槐街", r"古槐街"),
    ("回民街", r"回民街"),
    ("五一路", r"五一路"),
    ("西顺河沿儿", r"西顺河沿(?:儿)?"),
    ("北四道街", r"北四道街"),
]

ADDRESS_RE = re.compile(
    r"(?P<address>[\u4e00-\u9fff]{2,14}(?:路|街|巷|道|大道|胡同|市场|商场|小吃街|路口|校区|医院|宾馆|农贸市场|高中|中学|大学)(?:[甲乙丙A-Za-z]?\d{1,4}(?:号|弄|栋|座)?)?)"
)
ADDRESS_BAD_RE = re.compile(
    r"因为|而且|只是|有些|大都|不信|基本|早上|现在|据说|古代|行刑|想吃|好吃|市场买|市场价|菜市场|海鲜市场|理发|路边|街边|不如|不一定|别骂|看顶|弯路|公路|马路|脑回路|跑路|过马路|上路|^大街$|味道|口感|地方|应该|可以|不能|附近|怎么|哪个|一个|以前街|解题思路|华人路|热河路|泰州路|路过|过年|学校门口|网红市场|著名|高速路|春节|回家路|交警|改装电摩|退屋里市场|沈阳有一条街"
)
STORE_RE = re.compile(
    r"(?P<store>[\u4e00-\u9fffA-Za-z0-9]{2,12}(?:餐馆|餐厅|饭店|酒家|酒楼|饭庄|面馆|粉店|小吃店|食府|大排档|烧烤店|包子铺|老字号|小吃街))"
)
STORE_SHORT_RE = re.compile(r"(?P<store>[\u4e00-\u9fffA-Za-z0-9]{2,8}(?:馆|楼|坊|轩|阁|居|堂|园))")
STORE_CALLED_RE = re.compile(r"(?:这个店叫|这家店叫|店叫|店名是|叫做)\s*(?P<store>[\u4e00-\u9fffA-Za-z0-9]{2,12}?)(?=\s*(?:在|位于|正门|附近|，|。|！|？|、|$))")
STORE_BAD_RE = re.compile(r"这家|那家|一家|一个|然后|就是|我们|现在|这里|附近|对面|里面|外地|本地|好吃|不好|味道|地方|推荐|视频|很多|什么|应该|古怪|今天|路边|大学|食堂|门口|鱼馆|宾馆|家家悦|沃尔玛|家楼|夹饼|来济宁|够小|老式|可能|网红|这不|^这|^那|^我|包都是")


def normalize_recognition(text: str) -> str:
    normalized = str(text or "")
    for source, target in sorted(ASR_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        # “蒜蓉粉”只应修正为“蒜蓉粉丝” when “丝”没有已经存在；
        # 直接 replace 会把“蒜蓉粉丝扇贝”破坏成“蒜蓉粉丝丝扇贝”。
        if source in {"蒜蓉粉", "蒜茸粉"}:
            normalized = re.sub(re.escape(source) + r"(?!丝)", target, normalized)
        else:
            normalized = normalized.replace(source, target)
    return normalized


def dish_name_is_plausible(name: str, line: str = "", source: str = "speech") -> bool:
    """Reject recognizer fragments that only look like a food suffix.

    The speech model frequently emits fragments such as “翻点牛肉” or “边点饭”.
    A candidate is useful only when the name itself is short, food-like, and the
    surrounding evidence does not identify it as a store, sentence, or action.
    This helper is shared by the media reclassifier and the map builder.
    """
    normalized_name = normalize_recognition(str(name or "")).strip(" ，。！？:：、()（）")
    normalized_line = normalize_recognition(str(line or ""))
    if len(normalized_name) < 2 or len(normalized_name) > 8:
        return False
    if normalized_name in GENERIC_DISH_STOP or GENERIC_DISH_BAD.search(normalized_name):
        return False
    if DISH_NAME_HARD_BAD.search(normalized_name):
        return False
    if GENERIC_DISH_PREFIX_BAD.search(normalized_name):
        return False
    if re.search(r"餐厅|饭店|酒家|酒楼|餐馆|面馆|粉店|食府|大排档|小吃店|店铺|街|路|市场|公司|大厦", normalized_name):
        return False
    # “山西菜/创意菜/好多菜”是类别或句子，不是可点的单道菜。
    if normalized_name.endswith("菜") and normalized_name not in {"凉菜", "泡菜", "酸菜", "梅菜"}:
        return False
    if re.search(r"上菜|点菜|做菜|看起来|没见过|不会烧|前面几个|有一个煎|其实印度", normalized_name):
        return False
    if normalized_line:
        if normalized_name == "蒸鸡" and re.search(r"蒸鸡价|蒸鸡蛋|鸡蛋羹|炖鸡蛋|炖蛋", normalized_line):
            return False
        # 店名后缀紧跟“店/馆/饭店”时，正则往往截取了店名的一半。
        if re.search(re.escape(normalized_name) + r"(?:店|馆|饭店|餐厅|餐馆)", normalized_line):
            return False
        position = normalized_line.find(normalized_name)
        if position >= 0:
            window = normalized_line[max(0, position - 28): position + len(normalized_name) + 36]
            if re.search(r"翻点|拍个|边点|点菜|上菜|有一个|其实印度|要吃个饭", window):
                return False
    return True


def combine_same_row_ocr(records):
    """Join only adjacent boxes on one frame, keeping original box provenance."""
    from dish_context import classify
    records = classify(records)
    result = list(records)
    by_frame = {}
    for record in records:
        if record.get("source") == "ocr" and record.get("image") and record.get("box"):
            by_frame.setdefault((record["image"], record.get("time")), []).append(record)
    for rows in by_frame.values():
        rows = sorted(rows, key=lambda row: min(p[0] for p in row["box"]))
        for left, right in zip(rows, rows[1:]):
            if left.get("evidenceRole") != "caption" or right.get("evidenceRole") != "caption":
                continue
            from dish_context import geometry
            a, b = geometry(left), geometry(right)
            if not a or not b or a[1] > a[0] * 2.2 or b[1] > b[0] * 2.2 or abs(a[2] - b[2]) > 15 or not .5 <= a[1] / max(b[1], 1) <= 2:
                continue
            lx0, lx1 = min(p[0] for p in left["box"]), max(p[0] for p in left["box"])
            rx0 = min(p[0] for p in right["box"])
            ly0, ly1 = min(p[1] for p in left["box"]), max(p[1] for p in left["box"])
            ry0, ry1 = min(p[1] for p in right["box"]), max(p[1] for p in right["box"])
            height = max(1, min(ly1 - ly0, ry1 - ry0))
            if min(ly1, ry1) - max(ly0, ry0) >= height * 0.7 and 0 <= rx0 - lx1 <= height * 1.2:
                result.append({**left, "text": left["text"] + right["text"], "score": min(left.get("score") or 0, right.get("score") or 0),
                               "originalBoxes": [left, right]})
    return result


def source_items(
    text: str,
    comments: list[dict] | None = None,
    timed_segments: list[dict] | None = None,
    subtitle_cues: list[dict] | None = None,
) -> list[dict]:
    """统一字幕、语音和 OCR 证据，保留来源时间以便截取画面。"""
    items = []
    for cue in subtitle_cues or []:
        line = str(cue.get("text", "")).strip()
        if line:
            items.append({
                "time": cue.get("start"),
                "end": cue.get("end"),
                "text": line,
                "source": "bilibili-subtitle",
            })
    # 有时间戳时不要再把同一段 transcript 作为无时间证据加入一次，避免
    # 一个菜因为“全文 + segment + 弹幕”被重复计数。
    segments = list(timed_segments or [])
    if not segments:
        for line in (text or "").splitlines():
            if line.strip():
                items.append({"time": None, "text": line.strip(), "source": "speech"})
    for segment in segments:
        line = str(segment.get("text", "")).strip()
        if line:
            items.append({"time": segment.get("start"), "end": segment.get("end"), "text": line, "source": "speech"})
    for item in comments or []:
        line = str(item.get("text", "")).strip()
        if line:
            items.append({**item, "time": item.get("time"), "text": line, "source": item.get("source", "comment"), "image": item.get("image", "")})
    return combine_same_row_ocr(items)


DISH_ORDER_RE = re.compile(r"点了|点菜|点的是|点个|点一|要吃|要一|来一|来个|来份|换|再来|上菜|招牌|菜单|这道|这份|这个菜|我这|吃的是|尝一下|尝尝|一份|一碗|一盘|一串|论个卖|我们要")
DISH_NEGATIVE_RE = re.compile(r"不是|没有|没见过|没吃|不吃|不好吃|不行|难吃|一般|不咋|避雷|别点|闭嘴|不代表|不推荐|不太想|盗版|假的|推荐.*去|听说")


def _dish_signal(name: str, line: str) -> tuple[bool, bool]:
    """判断一句证据是否更像点菜/品尝，或只是评论中的否定提及。"""
    normalized = normalize_recognition(line)
    position = normalized.find(name)
    if position < 0:
        position = 0
    window = normalized[max(0, position - 45): position + len(name) + 65]
    return _dish_direct_context(name, line), bool(DISH_NEGATIVE_RE.search(window))


def _dish_direct_context(name: str, line: str) -> bool:
    """Whether a line directly orders, prices, or identifies this dish."""
    normalized = normalize_recognition(line)
    position = normalized.find(name)
    if position < 0:
        match = re.search(re.escape(name), normalized, re.I)
        position = match.start() if match else -1
    if position < 0:
        return False
    window = normalized[max(0, position - 42): position + len(name) + 72]
    if DISH_NEGATIVE_RE.search(window):
        return False
    if DISH_ORDER_RE.search(window):
        return True
    if _candidate_price(normalized, name, position) is not None:
        return True
    return bool(re.search(r"招牌|菜单上|这道|这份|这个菜|点的是|吃的是|做得|味道|口感|一碗|一份|一盘|一串", window))


def _source_duration(item: dict) -> float | None:
    try:
        start = float(item.get("time"))
        end = float(item.get("end"))
    except (TypeError, ValueError):
        return None
    return max(0.0, end - start)


def _visual_text_without_overlay(line: str) -> str:
    text = normalize_recognition(line)
    text = re.sub(r"真探(?:唐仁杰|康仁杰|仁杰)|bilibili|lilibili", "", text, flags=re.I)
    text = re.sub(r"^[#iIlLbBs]+", "", text)
    return text.strip(" ，。！？:：、#")


def _is_concise_visual_label(name: str, line: str, item: dict) -> bool:
    if item.get("source") not in {"ocr", "bilibili-subtitle"}:
        return False
    content = _visual_text_without_overlay(line)
    normalized_name = normalize_recognition(name).strip(" ，。！？:：、")
    if not content or normalized_name not in content or len(content) > 24:
        return False
    if re.search(r"不是|没有|没见过|闭嘴|盗版|假的|因为|所以|里面|原料|食材|味道|口感", content):
        return False
    prefix = content.split(normalized_name, 1)[0].strip(" ，。！？:：、")
    suffix = content.split(normalized_name, 1)[1].strip(" ，。！？:：、")
    return (not prefix or prefix in {"这个", "这道", "这份", "这样", "这样的", "这是", "招牌", "特色", "吃着"}) and (not suffix or suffix in {"论个卖"})


def _candidate_hit_eligible(name: str, line: str, item: dict) -> tuple[bool, str]:
    """Keep only short, direct evidence; long Whisper segments are background only."""
    source = item.get("source", "speech")
    normalized = normalize_recognition(line)
    position = normalized.find(normalize_recognition(name))
    if source == "comment":
        return False, "comment-source"
    if position < 0:
        return False, "name-not-in-evidence"
    if source == "speech":
        duration = _source_duration(item)
        if duration is not None and duration > 8.0:
            return False, "speech-segment-too-long"
        if len(normalized) > 90:
            return False, "speech-fragment-too-long"
        if not _dish_direct_context(name, line):
            return False, "speech-not-direct"
        return True, ""
    if DISH_NEGATIVE_RE.search(normalized[max(0, position - 42): position + len(name) + 72]):
        return False, "negative-mention"
    if _dish_direct_context(name, line) or _is_concise_visual_label(name, line, item):
        return True, ""
    return False, "visual-text-not-direct"


def _subtitle_candidate_has_exact_ocr_name(candidate: dict, ocr_records: list[dict]) -> bool:
    """Require a CC dish name to match an independently parsed full OCR label."""
    return reconcile_subtitle_name_with_ocr(candidate, ocr_records) != "none"


def reconcile_subtitle_name_with_ocr(candidate: dict, ocr_records: list[dict]) -> str:
    """Normalize a CC lead-in only when repeated nearby OCR confirms the full dish name."""
    from dish_evidence import _one_character_apart, observation, strip_overlay, time_value, whole_name

    name = str(candidate.get("baseName") or candidate.get("name") or "").strip()
    stamp = time_value(candidate.get("nameEvidenceTime", candidate.get("sourceTime")))
    if not name or stamp is None:
        return "none"
    exact, normalized, variants = {}, {}, {}
    for record in ocr_records:
        record_time = time_value(record.get("time"))
        if record_time is None or abs(record_time - stamp) > 4.0:
            continue
        visible = observation({**record, "source": "ocr"})
        if not visible:
            line = strip_overlay(record.get("text", ""))
            parsed = whole_name(line, allow_unlisted=True) if len(line) <= 24 else None
            if parsed:
                parsed_name, parsed_variant = parsed
                visible = {"name": parsed_name, "variant": parsed_variant, "source": "ocr", "time": record_time, "text": line, "price": None, "phase": "presentation", "image": record.get("image", "") }
        if not visible:
            continue
        if candidate.get("price") is not None and visible.get("price") not in (None, candidate.get("price")):
            continue
        visible_name = str(visible.get("name") or "")
        if visible_name == name:
            exact.setdefault(visible_name, []).append(visible)
        elif any(name.startswith(prefix) and name[len(prefix):] == visible_name for prefix in ("好", "嗯", "啊", "哦")):
            normalized.setdefault(visible_name, []).append(visible)
        elif _one_character_apart(name, visible_name):
            variants.setdefault(visible_name, []).append(visible)
    if exact:
        return "exact"
    choices = [(key, rows) for key, rows in normalized.items() if len({row["time"] for row in rows}) >= 2]
    if len(choices) == 1:
        visible_name, rows = choices[0]
        variant = str(candidate.get("variant") or "")
        candidate["baseName"] = visible_name
        candidate["name"] = f"{visible_name}（{variant}）" if variant else visible_name
        candidate["dedupKey"] = f"{visible_name.lower()}|{variant}"
        candidate["subtitleNameNormalizedFromOcr"] = True
        _merge_subtitle_ocr_rows(candidate, rows)
        return "normalized"
    choices = [(key, rows) for key, rows in variants.items() if len({row["time"] for row in rows}) >= 2]
    if len(choices) == 1:
        visible_name, rows = choices[0]
        candidate["ocrNameConflict"] = True
        candidate["subtitleOcrMismatch"] = True
        candidate["autoSelectable"] = False
        alternatives = list(candidate.get("ocrNameAlternatives") or [])
        alternatives.append({"name": visible_name, "count": len({row["time"] for row in rows}), "primaryCount": 0, "evidence": list(dict.fromkeys(row.get("text", "") for row in rows))})
        candidate["ocrNameAlternatives"] = alternatives
        _merge_subtitle_ocr_rows(candidate, rows)
        return "mismatch"
    return "none"


def prepare_subtitle_candidate_for_review(candidate: dict, ocr_records: list[dict]) -> str:
    """Keep an aligned CC candidate when per-cue OCR is absent, but never auto-select it."""
    match = reconcile_subtitle_name_with_ocr(candidate, ocr_records)
    if match == "none":
        candidate["subtitleOcrUnconfirmed"] = True
        candidate["autoSelectable"] = False
    return match


def _merge_subtitle_ocr_rows(candidate: dict, rows: list[dict]) -> None:
    observations = list(candidate.get("observations") or [])
    evidence = list(candidate.get("evidence") or [])
    images = list(candidate.get("imageCandidates") or [])
    seen = {item.get("image") for item in images if isinstance(item, dict)}
    for row in rows:
        if row not in observations:
            observations.append(row)
        if row.get("text") and row["text"] not in evidence:
            evidence.append(row["text"])
        if row.get("image") and row["image"] not in seen:
            images.append({"image": row["image"], "time": row["time"], "phase": row.get("phase", "presentation"), "relation": "visible-text"})
            seen.add(row["image"])
    candidate["observations"] = observations
    candidate["evidence"] = evidence
    candidate["imageCandidates"] = images


def _dish_quality(name: str, hits: list[tuple[float | None, str, dict]]) -> dict:
    unique = {}
    for stamp, line, item in hits:
        key = (item.get("source", "speech"), stamp, line.strip())
        unique[key] = (stamp, line, item)
    records = list(unique.values())
    speech = [record for record in records if record[2].get("source") == "speech"]
    subtitles = [record for record in records if record[2].get("source") == "bilibili-subtitle"]
    ocr = [record for record in records if record[2].get("source") == "ocr"]
    comments = [record for record in records if record[2].get("source") == "comment"]
    signals = [_dish_signal(name, line) for _, line, _ in records]
    order_count = sum(1 for order, _ in signals if order)
    negative_count = sum(1 for _, negative in signals if negative)
    price_count = sum(1 for _, line, _ in records if _candidate_price(normalize_recognition(line), name, normalize_recognition(line).find(name)) is not None)
    primary = speech + subtitles + ocr
    # B 站字幕和烧录字幕优先于 Whisper；弹幕永远不作为菜品证据。
    score = min(0.62, 0.30 + min(0.28, len(subtitles) * 0.14 + len(ocr) * 0.08 + len(speech) * 0.06))
    score += min(0.22, order_count * 0.08)
    score += min(0.12, len(comments) * 0.025)
    score += min(0.10, price_count * 0.05)
    score -= min(0.32, negative_count * 0.10)
    selected = bool(
        primary
        and (order_count > 0 or price_count > 0 or len(primary) >= 2)
        and negative_count < len(records)
    )
    if not primary and (negative_count or order_count == 0):
        selected = False
    return {
        "score": round(max(0.05, min(0.99, score)), 2),
        "selected": selected,
        "speechCount": len(speech),
        "subtitleCount": len(subtitles),
        "ocrCount": len(ocr),
        "commentCount": len(comments),
        "orderEvidenceCount": order_count,
        "negativeEvidenceCount": negative_count,
    }


def evidence_candidates(patterns: list[tuple[str, str]], text: str, comments: list[dict], frame_paths: list[str] | None = None, timed_segments: list[dict] | None = None) -> list[dict]:
    frame_paths = frame_paths or []
    sources = source_items(text, comments, timed_segments)
    results = []
    for canonical, pattern in patterns:
        hits = [(item.get("time"), item.get("text", "").strip(), item) for item in sources if re.search(pattern, normalize_recognition(item.get("text", "")), re.I)]
        if not hits:
            continue
        evidence = []
        for stamp, line, _ in hits:
            if line not in evidence:
                evidence.append(line)
            if len(evidence) >= 4:
                break
        ordered_hit = next((stamp for stamp, line, _ in hits if stamp is not None and _dish_direct_context(canonical, line)), None)
        stamp = ordered_hit if ordered_hit is not None else next((stamp for stamp, _, _ in hits if stamp is not None), None)
        image = ""
        if stamp is not None and frame_paths:
            index = frame_index_for_time(frame_paths, float(stamp))
            image = frame_paths[index]
        source = next((item.get("source") for _, _, item in hits), "speech")
        results.append({
            "name": canonical,
            "sourceTime": stamp,
            "image": image,
            "evidence": evidence,
            "confidence": "comment" if source == "comment" else "speech",
            "source": source or "speech",
            "quality": 0.82 if source == "speech" else 0.42,
        })
    return results


def address_candidates(text: str, comments: list[dict], timed_segments: list[dict] | None = None) -> list[dict]:
    """提取视频口播、弹幕或 OCR 中出现的道路/街巷地标。"""
    items = source_items(text, comments, timed_segments)
    result = [
        item for item in evidence_candidates(LOCATION_PATTERNS, text, comments, [], timed_segments)
        if len(str(item.get("name") or "")) >= 3 and not ADDRESS_BAD_RE.search(str(item.get("name") or ""))
    ]
    seen = {item["name"] for item in result}
    for item in items:
        normalized = normalize_recognition(item.get("text", ""))
        for match in ADDRESS_RE.finditer(normalized):
            address = match.group("address").strip(" ，。！？:：")
            address = re.sub(r"^(?:再往前走都是|再往前走是|沈阳有一条|有一条|然后走到|走到|这家店在|是不是在|就在|位于|在)", "", address)
            has_route_word = bool(re.search(r"路|街|巷|大道|胡同|市场|小吃街|商场|路口|校区|医院|宾馆|农贸市场|高中|中学|大学", address))
            looks_like_sentence = bool(re.search(r"味道|口感|地方|知道|应该|可以|不能|很多|这个|那个|就是|然后|还是|我觉得|还得是|干饭我", address))
            bad_prefix = re.match(r"^(?:这不|这条|到|刚刚|谁会|几年前|老式|然后|就在|我在|这里|那家|旁边)", address)
            before = normalized[max(0, match.start() - 42): match.start()]
            after = normalized[match.end(): match.end() + 30]
            address_cue = bool(re.search(r"地址|位于|在|就在|店在|门口|对面|旁边|附近|沿着|走到|路上|街上|市场里|医院边", before + after))
            if address in seen or len(address) < 3 or not has_route_word or looks_like_sentence or bad_prefix or ADDRESS_BAD_RE.search(address) or "和" in address or address in {"这个街", "很多街", "一条街"} or not address_cue:
                continue
            seen.add(address)
            result.append({
                "name": address,
                "sourceTime": item.get("time"),
                "image": "",
                "evidence": [item.get("text", "")],
                "confidence": "comment" if item.get("source") == "comment" else "speech",
                "source": item.get("source", "speech"),
                "quality": 0.72 if item.get("source") == "speech" else 0.35,
            })
            if len(result) >= 30:
                return result
    return result


def store_candidates(text: str, comments: list[dict], timed_segments: list[dict] | None = None) -> list[dict]:
    """从口播/弹幕中发现店名后缀，补充城市合集里标题没有店名的情况。"""
    items = source_items(text, comments, timed_segments)
    result = evidence_candidates(STORE_PATTERNS, text, comments, [], timed_segments)
    seen = {item["name"] for item in result}
    for item in items:
        raw = item.get("text", "")
        normalized = normalize_recognition(raw)
        matches = list(STORE_RE.finditer(normalized))
        called_matches = list(STORE_CALLED_RE.finditer(normalized))
        for called in called_matches:
            # 将“这个店叫老胖油饼，在西大街……”这类明确店名证据放在
            # 普通后缀匹配之前；名称仍标记为弹幕候选，需人工核对。
            if called.group("store"):
                matches.insert(0, called)
        if not matches and len(raw) <= 24:
            matches = list(STORE_SHORT_RE.finditer(normalized))
        for match in matches:
            name = match.group("store").strip(" ，。！？:：")
            if name in seen or len(name) < 3 or STORE_BAD_RE.search(name):
                continue
            # 过长句子通常是弹幕评论，不是店名；优先保留具有店铺后缀的短名称。
            if len(name) > 14 or (match.re is STORE_SHORT_RE and len(name) > 6) or (len(raw) > 36 and match.re is not STORE_CALLED_RE):
                continue
            seen.add(name)
            result.append({
                "name": name,
                "sourceTime": item.get("time"),
                "image": "",
                "evidence": [raw],
                "confidence": "comment" if item.get("source") == "comment" else "speech",
                "source": item.get("source", "speech"),
                "quality": 0.72 if item.get("source") == "speech" else 0.35,
                "explicitName": match.re is STORE_CALLED_RE,
            })
            if len(result) >= 30:
                return result
    return result


def review_candidates(text: str, comments: list[dict], timed_segments: list[dict] | None = None) -> list[dict]:
    positive = re.compile(r"好吃|不错|很香|香醇|嫩|软糯|不腻|值得|一绝|上头|满意|有层次|鲜|清甜|口感不错")
    negative = re.compile(r"不好吃|不行|难吃|一般|不咋|不太|太甜|甜口|糊弄|避雷|不值得|没味|拉中|不代表")
    sources = [(item.get("time"), item.get("text", "")) for item in source_items(text, comments, timed_segments)]
    candidates = []
    for stamp, line in sources:
        line = line.strip()
        if len(line) < 5 or not (positive.search(line) or negative.search(line)):
            continue
        candidates.append({"time": stamp, "text": line, "sentiment": "positive" if positive.search(line) and not negative.search(line) else "negative" if negative.search(line) else "mixed"})
    # 先保留博主语音中较长的评价，再补充少量弹幕观点。
    # 有时间戳的是视频语音，优先于无时间戳的公开弹幕，避免把评论区观点
    # 误写成博主整体评价。
    candidates.sort(key=lambda item: (item["time"] is None, -len(item["text"])))
    deduped = []
    seen = set()
    for item in candidates:
        if item["text"] in seen:
            continue
        seen.add(item["text"])
        deduped.append(item)
        if len(deduped) >= 12:
            break
    return deduped


def _nearby_price(text: str, position: int) -> float | None:
    # 价格必须出现在菜名附近；整段消费总价通常离菜名很远，不能直接
    # 充当单道菜价格。
    # 单品价格通常紧邻菜名；把“整桌三百九十/两个人一百九十九”
    # 等同句中较远的数字排除，避免误贴到最后一个菜名。
    window = text[max(0, position - 24): position + 48]

    def chinese_amount(value: str) -> float | None:
        """Parse colloquial Chinese money amounts (一百九十九、一千五、四十二)."""
        value = str(value or "").strip()
        value = re.sub(r"[多来余几]$", "", value)
        if not value:
            return None
        digits = {"零": 0, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        if all(char in digits for char in value):
            # “四十二”走下面的单位解析；没有单位的“二四”只作为 24 的口语写法。
            if len(value) > 1:
                return float("".join(str(digits[char]) for char in value))
            return float(digits[value])
        units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
        total = 0
        section = 0
        number = 0
        last_unit = 1
        for char in value:
            if char in digits:
                number = digits[char]
                continue
            unit = units.get(char)
            if unit is None:
                continue
            if number == 0:
                number = 1
            if unit >= 10000:
                section += number
                total += section * unit
                section = 0
            else:
                section += number * unit
            last_unit = unit
            number = 0
        if number:
            # 中文口语常把“一千五”省略成 1500、“一百五”省略成 150。
            if last_unit >= 100:
                section += number * (last_unit // 10)
            else:
                section += number
        amount = total + section
        return float(amount) if amount else None

    # 数字价格，兼容“人民币42/港币563/¥*905.4”以及单位在前后的写法。
    match = re.search(r"(?:¥|￥|人民币|港币|港元)\s*\*?\s*([0-9]+(?:\.[0-9]+)?)", window)
    if not match:
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:元|块|块钱|块一个|钱|港币|港元)", window)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            return None

    # 中文金额可带“人民币/港币”而没有“元”字，例如“人民币四十二”。
    half_match = re.search(r"([一两二三四五六七八九十百千万零]+)\s*(?:元|块)\s*五(?:毛)?", window)
    if half_match:
        base = chinese_amount(half_match.group(1))
        if base is not None:
            return base + 0.5
    match = re.search(r"(?:人民币|港币|港元)\s*([一两二三四五六七八九十百千万零]+(?:多|来|余|几)?)", window)
    if not match:
        match = re.search(r"([一两二三四五六七八九十百千万零]+(?:多|来|余|几)?)\s*(?:元|块|块钱|钱)", window)
    if match:
        return chinese_amount(match.group(1))
    return None


def _candidate_price(text: str, name: str, position: int) -> float | None:
    """只保留靠近菜名的单品价，排除整桌/套餐/两人消费总价。"""
    if position < 0:
        return None
    price = _nearby_price(text, position)
    if price is None:
        return None
    window = text[max(0, position - 35): position + 65]
    if price > 500:
        return None
    total_words = re.search(r"两个人|两位|一桌|总共|一共|消费|花了|买单|结账|套餐|整桌|合计|拼盘|点了一个|两米饭|一桌菜", window)
    direct_price = re.search(
        re.escape(name) + r"[^。！？\n]{0,14}(?:(?:¥|￥|人民币|港币|港元)\s*\*?\s*[0-9一两二三四五六七八九十百千万零]+|[0-9一两二三四五六七八九十百千万零]+\s*(?:¥|￥|人民币|港币|港元|元|块|钱))",
        window,
    )
    # 有些口播先报价格再说菜名，例如“240块钱的蟹肉炒饭”。
    reverse_direct = re.search(
        r"(?:¥|￥|人民币|港币|港元)?\s*[0-9一两二三四五六七八九十百千万零]+\s*(?:元|块|钱|港币|港元)?[^。！？\n]{0,12}" + re.escape(name),
        window,
    )
    general_price = re.search(r"平时|以前|昨天|上次|通常|一般|别家|外地|市场价|人均|我吃(?:了)?[一二两三四五六七八九十百千万0-9几多来]*块|他吃(?:了)?[一二两三四五六七八九十百千万0-9几多来]*块|吃了十|吃了二十|四十多|几十块", window)
    explicit_price_context = re.search(r"这(?:道|份|碗|盘)|我这|点了|点的是|来(?:一|个|份)|要(?:一|个|份)|一份|一碗|一盘|每(?:份|个)|标价|价格", window)
    if general_price and not explicit_price_context:
        return None
    if total_words and (not direct_price and not reverse_direct or window.count(name) > 1):
        return None
    return price


def _price_from_candidate_context(name: str, evidence: list[str], hits: list[tuple[float | None, str, dict]], sources: list[tuple[float | None, str, dict]]) -> tuple[float | None, str]:
    """Find a price in the dish line or in a nearby timed speech segment.

    Whisper often emits “买了一份海南鸡饭” and “人民币四十二” as separate
    segments. Looking a few seconds around the dish recovers that price while
    still rejecting a distant total bill.
    """
    has_speech_hit = any(item.get("source") == "speech" for _, _, item in hits)
    for line in evidence:
        normalized_line = normalize_recognition(line)
        position = normalized_line.find(name)
        if position < 0:
            alias_match = re.search(re.escape(name), normalized_line, re.I)
            position = alias_match.start() if alias_match else -1
        if position < 0:
            continue
        price = _candidate_price(normalized_line, name, position)
        if price is not None:
            # 弹幕单独说“我是七块”通常是评论者自己的价格；只有它
            # 同时点名这道菜，或菜名在博主语音中出现，才保留。
            if has_speech_hit or name in normalized_line:
                return price, line
    stamps = [float(stamp) for stamp, _, _ in hits if stamp is not None]
    for stamp in stamps:
        for other_stamp, other_line, other_item in sources:
            # 只用博主语音中的临近价格补全弹幕菜名；评论区的数字经常
            # 是别人自己的消费或玩笑，不能反推博主这道菜的价格。
            if other_item.get("source") not in {"speech", "bilibili-subtitle", "ocr"} or other_stamp is None or abs(float(other_stamp) - stamp) > 1.8:
                continue
            normalized_other = normalize_recognition(str(other_line or ""))
            if len(normalized_other) > 24 or not re.search(r"¥|￥|人民币|元|块|钱", normalized_other):
                continue
            if re.search(r"我吃|他吃|平时|以前|昨天|上次|通常|一般|人均|两个人|两位|一共|总共|套餐|这顿", normalized_other) and not re.search(r"这(?:道|份|碗|盘)|我这|一份|一碗|一盘|小份|大份", normalized_other):
                continue
            # 把菜名放到临近价格前，复用单品/总价排除逻辑。
            price = _candidate_price(f"{name}{normalized_other}", name, 0)
            if price is not None:
                return price, other_line
    return None, ""


def normalize_dish_name(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    normalized = normalize_recognition(normalized)
    return re.sub(r"[\s，。！？：:、（）()【】\[\]{}·•/\\_\-]+", "", normalized)


def scaled_frame_height(media: dict) -> int | None:
    try:
        width, height = int(media.get("width", 0)), int(media.get("height", 0))
    except (AttributeError, TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return round(height * min(1.0, 1440 / max(width, height)))


def is_caption_sized_ocr_line(record: dict) -> bool:
    """Exclude small background/menu text while retaining subtitle-sized OCR anywhere in frame."""
    box = record.get("box")
    try:
        frame_height = float(record.get("frameHeight", 0))
        ys = [float(point[1]) for point in box if len(point) >= 2]
    except (TypeError, ValueError, IndexError):
        return True
    if frame_height <= 0 or not ys:
        return True
    min_height = max(20.0, frame_height * 0.03)
    return max(ys) - min(ys) >= min_height


def is_location_name_candidate(name: str, fields: dict) -> bool:
    name_key = normalize_dish_name(name)
    province = normalize_dish_name(fields.get("province", ""))
    city = normalize_dish_name(fields.get("city", ""))
    keys = {key for key in (province, city, province + city, city + "市", province + "省", province + city + "市") if key}
    return bool(name_key and name_key in keys)


def dish_variant(name: str) -> tuple[str, str]:
    normalized = unicodedata.normalize("NFKC", str(name or "")).strip()
    patterns = (
        r"[（(]\s*(小份|大份|半份|整份|单人|双人|一人|两人|半只|整只|一斤半|半斤|一斤|每斤|每份)\s*[）)]$",
        r"(?:小份|大份|半份|整份|单人|双人|一人|两人|半只|整只|一斤半|半斤|一斤|每斤|每份)$",
        r"(?:[一二两三四五六七八九十百0-9]+(?:斤|克|只|个|份))$",
    )
    for pattern in patterns:
        match = re.search(pattern, normalized, re.I)
        if match:
            variant = match.group(0).strip("（）() ")
            base = normalized[:match.start()].strip(" -_（）()")
            return base or normalized, variant
    return normalized, ""


def dish_dedup_key(item_or_name) -> str:
    if isinstance(item_or_name, dict):
        name = item_or_name.get("baseName") or item_or_name.get("name") or ""
        variant = item_or_name.get("variant") or ""
    else:
        name = item_or_name
        variant = ""
    base, inferred_variant = dish_variant(name)
    variant = variant or inferred_variant
    return f"{normalize_dish_name(base)}|{normalize_dish_name(variant)}"


def _ingredient_only(name: str, line: str) -> bool:
    normalized_name = normalize_recognition(str(name or "")).strip(" ，。！？:：、")
    normalized_line = normalize_recognition(str(line or ""))
    position = normalized_line.find(normalized_name)
    if position < 0:
        return False
    window = normalized_line[max(0, position - 34): position + len(normalized_name) + 48]
    has_direct = bool(DISH_ORDER_RE.search(window) or re.search(r"招牌|菜单|这道|这份|这个菜|点的是|吃的是", window))
    has_price = _nearby_price(normalized_line, position) is not None
    return (normalized_name in INGREDIENT_TERMS or bool(re.search(r"蒜蓉粉丝|葱花|姜丝|小米辣", normalized_name))) and bool(INGREDIENT_CONTEXT_RE.search(window)) and not has_direct and not has_price


def _variant_from_context(name: str, evidence: list[str]) -> str:
    pattern = re.compile(r"(?:小份|大份|半份|整份|单人|双人|一人|两人|半只|整只|一斤半|半斤|一斤|每斤|每份|[一二两三四五六七八九十百0-9]+(?:斤|克|只|个|份))")
    for line in evidence or []:
        normalized = normalize_recognition(str(line or ""))
        position = normalized.find(normalize_recognition(name))
        if position < 0:
            continue
        window = normalized[position + len(name): position + len(name) + 36]
        match = pattern.search(window)
        if match:
            return match.group(0)
    return ""


def _candidate_observation(item: dict) -> dict:
    evidence = item.get("evidence") if isinstance(item.get("evidence"), list) else [item.get("evidence", "")]
    return {
        "name": item.get("name", ""),
        "source": item.get("evidenceSource", "speech"),
        "time": item.get("sourceTime"),
        "text": "；".join(str(value).strip() for value in evidence if str(value).strip()),
        "price": item.get("price"),
        "priceEvidence": item.get("priceEvidence", ""),
        "image": item.get("image", ""),
    }


def _hit_observations(name: str, hits: list[tuple[float | None, str, dict]]) -> list[dict]:
    observations = []
    for stamp, line, item in hits:
        normalized = normalize_recognition(str(line or ""))
        position = normalized.find(normalize_recognition(name))
        price = _candidate_price(normalized, name, position) if position >= 0 else None
        observations.append({
            "name": name,
            "source": item.get("source", "speech"),
            "time": stamp,
            "text": str(line or "").strip(),
            "price": price,
            "priceEvidence": str(line or "").strip() if price is not None else "",
            "image": item.get("image", ""),
        })
    return observations


def merge_dish_candidates(candidates: list[dict]) -> list[dict]:
    """Merge subtitle/OCR/Whisper observations into one candidate per dish variant."""
    grouped = {}
    order = []
    source_rank = {"bilibili-subtitle": 0, "ocr": 1, "speech": 2, "comment": 9}
    for item in candidates or []:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        base, inferred_variant = dish_variant(str(item.get("name") or "").strip())
        variant = str(item.get("variant") or inferred_variant).strip()
        key = dish_dedup_key({"baseName": base, "variant": variant})
        if key not in grouped:
            grouped[key] = {
                **item,
                "name": f"{base}（{variant}）" if variant else base,
                "baseName": base,
            "variant": variant,
                "dedupKey": key,
                "evidence": list(item.get("evidence") or []) if isinstance(item.get("evidence"), list) else [str(item.get("evidence") or "")],
                "observations": [],
                "imageCandidates": list(item.get("imageCandidates") or []),
                "priceObservations": [],
            }
            order.append(key)
        merged = grouped[key]
        raw_observations = item.get("observations") if isinstance(item.get("observations"), list) else [_candidate_observation(item)]
        for observation in raw_observations:
            if observation not in merged["observations"]:
                merged["observations"].append(observation)
        for evidence in (item.get("evidence") if isinstance(item.get("evidence"), list) else [item.get("evidence", "")]):
            evidence = str(evidence or "").strip()
            if evidence and evidence not in merged["evidence"]:
                merged["evidence"].append(evidence)
        raw_prices = item.get("priceObservations") if isinstance(item.get("priceObservations"), list) else []
        if not raw_prices and item.get("price") not in (None, ""):
            raw_prices = [{"price": item.get("price"), "evidence": item.get("priceEvidence", ""), "time": item.get("sourceTime")}]
        for price_observation in raw_prices:
            if price_observation not in merged["priceObservations"]:
                merged["priceObservations"].append(price_observation)
        image = str(item.get("image") or "")
        if image and image not in [entry.get("image") for entry in merged["imageCandidates"] if isinstance(entry, dict)]:
            merged["imageCandidates"].append({"image": image, "time": item.get("imageTime", item.get("sourceTime")), "relation": "candidate"})
        for image in item.get("contextImages") or []:
            if image and image not in [entry.get("image") for entry in merged["imageCandidates"] if isinstance(entry, dict)]:
                merged["imageCandidates"].append({"image": image, "time": item.get("sourceTime"), "relation": "context"})
        current_source = str(merged.get("evidenceSource") or "speech")
        item_source = str(item.get("evidenceSource") or "speech")
        merged["evidenceSource"] = "+".join(sorted(set(current_source.split("+") + item_source.split("+")), key=lambda value: source_rank.get(value, 5)))
        if source_rank.get(item_source.split("+")[0], 5) < source_rank.get(current_source.split("+")[0], 5):
            for field in ("sourceTime", "imageTime", "image", "description"):
                if item.get(field) not in (None, ""):
                    merged[field] = item[field]
        merged["selected"] = bool(merged.get("selected") or item.get("selected"))
        merged["score"] = max(float(merged.get("score") or 0), float(item.get("score") or 0))
        merged["ocrNameConflict"] = bool(merged.get("ocrNameConflict") or item.get("ocrNameConflict"))
        merged["autoSelectable"] = bool(merged.get("autoSelectable") or item_source.split("+")[0] in {"bilibili-subtitle", "ocr"}) and not merged["ocrNameConflict"]
    results = []
    for key in order:
        item = grouped[key]
        prices = sorted({float(entry["price"]) for entry in item["priceObservations"] if entry.get("price") not in (None, "")})
        item["priceConflict"] = len(prices) > 1
        item["price"] = prices[0] if len(prices) == 1 else None
        if item["priceConflict"]:
            item["priceEvidence"] = "；".join(str(entry.get("evidence") or f"{entry['price']}元") for entry in item["priceObservations"])
        elif prices:
            item["priceEvidence"] = next((entry.get("evidence", "") for entry in item["priceObservations"] if entry.get("price") == prices[0]), item.get("priceEvidence", ""))
        item["evidence"] = item["evidence"][:6]
        item["observations"] = item["observations"][:12]
        item["imageCandidates"] = item["imageCandidates"][:12]
        item["autoSelectable"] = bool(item.get("autoSelectable") or any(source in item.get("evidenceSource", "") for source in ("bilibili-subtitle", "ocr"))) and not item.get("ocrNameConflict")
        results.append(item)
    # 固定词表可能同时命中完整菜名和其中的短词，例如“蒜蓉粉丝扇贝”+
    # “蒜蓉粉丝”。同一证据窗口内没有独立价格/图片时只保留完整名称。
    kept = []
    for candidate in results:
        short_name = normalize_dish_name(candidate.get("baseName") or candidate.get("name"))
        shadowed = False
        for longer in results:
            if longer is candidate:
                continue
            long_name = normalize_dish_name(longer.get("baseName") or longer.get("name"))
            if len(long_name) <= len(short_name) or short_name not in long_name:
                continue
            short_observations = candidate.get("observations", [])
            long_observations = longer.get("observations", [])
            same_window = False
            for short_observation in short_observations:
                for long_observation in long_observations:
                    short_time = short_observation.get("time")
                    long_time = long_observation.get("time")
                    close = short_time is not None and long_time is not None and abs(float(short_time) - float(long_time)) <= 2
                    same_text = short_observation.get("text") and short_observation.get("text") == long_observation.get("text")
                    if close and same_text:
                        same_window = True
                        break
                if same_window:
                    break
            if same_window:
                shadowed = True
                break
        if not shadowed:
            kept.append(candidate)
    return kept


def candidates_from_text(
    text: str,
    comments: list[dict] | None = None,
    frame_paths: list[str] | None = None,
    timed_segments: list[dict] | None = None,
    subtitle_cues: list[dict] | None = None,
    return_metadata: bool = False,
) -> list[dict] | dict:
    from dish_evidence import extract_dish_evidence

    result = extract_dish_evidence(source_items(text, comments, timed_segments, subtitle_cues))
    return result if return_metadata else result["candidates"]

def frame_pts_from_log(text):
    return [round(float(value), 3) for value in re.findall(r"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:([0-9.eE+-]+)", text)]


def frame_coverage(frame_times, duration):
    values = sorted(float(value) for value in frame_times.values() if isinstance(value, (int, float)) and math.isfinite(float(value)))
    gaps = [right - left for left, right in zip(values, values[1:])]
    complete = bool(values and duration and values[0] <= 0.75 and values[-1] >= float(duration) - 0.75 and max(gaps or [0]) <= 1.1)
    return {"frames": len(values), "duration": duration, "firstTime": values[0] if values else None,
            "lastTime": values[-1] if values else None, "maxGap": max(gaps or [0]), "complete": complete}


def source_digest(path, cancel_event=None):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            check_cancelled(cancel_event)
            checksum.update(chunk)
    return checksum.hexdigest()


def readable_frame(root, workdir, reference):
    from PIL import Image
    if not isinstance(reference, str) or not reference:
        return False
    try:
        path = (root / reference).resolve()
        if not path.is_relative_to(workdir.resolve()):
            return False
        with Image.open(path) as image:
            image.load()
        return True
    except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
        return False


def media_cache_present(manifest, path):
    if not isinstance(manifest, dict) or not manifest.get("sha256") or not path.is_file():
        return False
    try:
        info = path.stat()
        return info.st_size == manifest.get("bytes") and (
            info.st_mtime_ns == manifest.get("mtimeNs") or source_digest(path) == manifest["sha256"])
    except OSError:
        return False


def reusable_result(result, workdir, fingerprint, digest, cancel_event=None):
    ocr = result.get("ocr") or {}
    frames = result.get("screenshots")
    manifest = result.get("media") or {}
    if (not digest or not isinstance(manifest, dict) or manifest.get("sha256") != digest
            or result.get("analysisVersion") != ANALYSIS_VERSION or result.get("analysisFingerprint") != fingerprint
            or result.get("analysisComplete") is not True or not (result.get("frameCoverage") or {}).get("complete")
            or not isinstance(ocr, dict) or ocr.get("status") != "ok" or not ocr.get("inputFrames")
            or ocr.get("inputFrames") != ocr.get("processedFrames") or not isinstance(frames, list) or not frames):
        return False
    candidates = result.get("dishCandidates", [])
    if not isinstance(candidates, list) or any(not isinstance(d, dict) for d in candidates):
        return False
    references = [*frames, *(d["image"] for d in candidates if d.get("image"))]
    for reference in references:
        check_cancelled(cancel_event)
        if not readable_frame(workdir.parent.parent, workdir, reference):
            return False
    return True


def timeline_evidence_frames(workdir, ffmpeg, cancel_event=None, progress_callback=None, digest=None):
    """Sample the entire video; showinfo retains selected input PTS, not fps output PTS."""
    source = workdir / "video.m4s"
    if not ffmpeg or not source.is_file():
        return [], {}
    digest = digest or source_digest(source, cancel_event)
    source_key = hashlib.sha256(f"{digest}:select-pts-2fps-v2".encode()).hexdigest()[:16]
    manifest_path = workdir / "timeline-frames.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        frames = manifest.get("frames", [])
        if manifest.get("sourceKey") == source_key and frames and all(readable_frame(workdir.parent.parent, workdir, frame["image"]) for frame in frames):
            return [frame["image"] for frame in frames], {frame["image"]: frame["time"] for frame in frames}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    folder = workdir / "timeline-frames" / source_key
    folder.mkdir(parents=True, exist_ok=True)
    log_path = folder / "frame-pts.log"
    if progress_callback:
        progress_callback("keyframes", "正在覆盖完整视频时间轴，每秒取两帧并记录原始时间戳")
    scale = "scale='iw*min(1,1440/max(iw,ih))':'ih*min(1,1440/max(iw,ih))':flags=lanczos"
    with log_path.open("w", encoding="utf-8") as handle:
        run_cancellable_process([ffmpeg, "-y", "-i", str(source), "-vf", rf"select=isnan(prev_selected_t)+gte(t-prev_selected_t\,0.5),{scale},showinfo", "-fps_mode", "vfr", str(folder / "frame-%06d.jpg")], 2400, cancel_event, stderr_handle=handle)
    paths = sorted(folder.glob("frame-*.jpg"))
    times = frame_pts_from_log(log_path.read_text(encoding="utf-8", errors="replace"))
    if not paths or len(paths) != len(times):
        raise ValueError("视频取帧与原始时间戳数量不匹配，停止生成候选，避免错误定位")
    frames = [{"image": image.relative_to(workdir.parent.parent).as_posix(), "time": stamp} for image, stamp in zip(paths, times)]
    AnalysisJobManager._write(manifest_path, {"sourceKey": source_key, "sampling": "half-second-input-pts", "frames": frames})
    return [frame["image"] for frame in frames], {frame["image"]: frame["time"] for frame in frames}


def spread_sample_times(times, limit=48):
    times = sorted(set(times))
    if len(times) <= limit:
        return times
    return [times[round(index * (len(times) - 1) / (limit - 1))] for index in range(limit)]


def focused_evidence_frames(workdir, ffmpeg, segments, ocr_items, cancel_event=None, progress_callback=None, subtitle_cues=None, digest=None):
    """Speech only chooses resampling times; names still come from screen OCR."""
    source = workdir / "video.m4s"
    if not ffmpeg or not source.is_file():
        return []
    anchors = []
    visual_lines = [{**line, "time": item.get("time")} for item in ocr_items for line in item.get("subtitleLines", [])]
    from dish_evidence import observation
    missing_cues = [cue for cue in (subtitle_cues or []) if observation({"source": "bilibili-subtitle", "time": cue.get("start"), "text": cue.get("text")}) and not any(abs(float(item.get("time", -100)) - float(cue.get("start", 0))) <= 1 and str(cue.get("text", "")) in str(item.get("text", "")) for item in visual_lines)]
    for record in [*segments, *visual_lines, *missing_cues]:
        text = str(record.get("text") or "")
        stamp = record.get("start", record.get("time"))
        if stamp is None or len(text) > 45:
            continue
        if record in missing_cues or re.search(r"(?:\d+|[一二两三四五六七八九十百]+)\s*(?:元|块|钱|$)", text):
            anchors.append(float(stamp))
    existing = [float(item.get("time", -100)) for item in ocr_items]
    times, deferred, budgets = [], [], {}
    for stamp in sorted(set(anchors)):
        minute = int(stamp // 60)
        proposed = [round(max(0, stamp + delta / 4), 3) for delta in (-4, -3, -2, -1, 1, 2, 3, 4)]
        for point in proposed:
            if any(abs(point - old) < 0.08 for old in [*existing, *times]):
                continue
            if budgets.get(minute, 0) >= 48:
                deferred.append(point)
                continue
            times.append(point)
            budgets[minute] = budgets.get(minute, 0) + 1
    AnalysisJobManager._write(workdir / "evidence-sampling-audit.json", {"requestedTimes": times, "deferredTimes": deferred, "perMinuteBudget": 48})
    directory = workdir / "evidence-frames"
    directory.mkdir(exist_ok=True)
    time_manifest_path = workdir / "evidence-frame-times.json"
    try:
        time_manifest = json.loads(time_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        time_manifest = {}
    version = digest or source_digest(source, cancel_event)
    digest = hashlib.sha256(version.encode()).hexdigest()[:8]
    images = []
    for index, stamp in enumerate(times):
        check_cancelled(cancel_event)
        if progress_callback and index % 12 == 0:
            progress_callback("evidence-frames", f"正在围绕报菜/报价时间补取字幕：{index}/{len(times)}")
        target = directory / f"request-{round(stamp * 1000):09d}-{digest}.jpg"
        relative = target.relative_to(workdir.parent.parent).as_posix()
        if relative not in time_manifest or not readable_frame(workdir.parent.parent, workdir, relative):
            temporary = target.with_name(target.stem + ".tmp.jpg")
            log_path = target.with_suffix(".pts.log")
            try:
                scale = "scale='iw*min(1,1440/max(iw,ih))':'ih*min(1,1440/max(iw,ih))':flags=lanczos"
                with log_path.open("w", encoding="utf-8") as handle:
                    run_cancellable_process([ffmpeg, "-y", "-copyts", "-ss", str(stamp), "-i", str(source), "-frames:v", "1", "-vf", f"showinfo,{scale}", str(temporary)], 90, cancel_event, stderr_handle=handle)
                actual_times = frame_pts_from_log(log_path.read_text(encoding="utf-8", errors="replace"))
                if not actual_times or not temporary.is_file():
                    continue
                actual_time = actual_times[0]
                os.replace(temporary, target)
                time_manifest[relative] = actual_time
                AnalysisJobManager._write(time_manifest_path, time_manifest)
            except (OSError, subprocess.SubprocessError):
                continue
        if target.is_file():
            images.append(relative)
    return images


def generate_manual_frames(root, video_id, start, end, progress_callback=None, cancel_event=None):
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", str(video_id or "")):
        raise ValueError("视频编号无效")
    start, end = float(start), float(end)
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or end - start > 20:
        raise ValueError("截图区间必须在视频内且不超过 20 秒")
    root = Path(root).resolve()
    workdir = (root / "analysis-work" / video_id).resolve()
    if not workdir.is_relative_to(root):
        raise ValueError("视频目录无效")
    source = workdir / "video.m4s"
    ffmpeg = ffmpeg_path()
    source_info = inspect_video(source, ffmpeg, decode_frame=True) if ffmpeg and source.is_file() else None
    if not source_info:
        raise ValueError("本地没有可解码视频，请先运行完整视频分析")
    if end > float(source_info.get("duration") or 0):
        raise ValueError("截图区间超过视频时长")
    directory = workdir / "manual-frames"
    directory.mkdir(parents=True, exist_ok=True)
    signature = source_digest(source, cancel_event)
    index_path = workdir / "manual-frame-index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        index = {}
    count = 12
    requested = [round(start + (end - start) * i / (count - 1), 3) for i in range(count)]
    records = []
    for position, stamp in enumerate(requested, start=1):
        check_cancelled(cancel_event)
        key = hashlib.sha256(f"{signature}:{stamp:.3f}".encode()).hexdigest()[:16]
        relative = index.get(key, "")
        target = (root / relative).resolve() if relative else directory / f"frame-{key}.jpg"
        if not target.is_relative_to(root):
            raise ValueError("截图路径无效")
        if not target.is_file():
            temporary = directory / f"frame-{key}.tmp.jpg"
            log_path = directory / f"frame-{key}.pts.log"
            if progress_callback:
                progress_callback("manual-frames", f"正在生成区间截图：{position}/{count}")
            scale = "scale='iw*min(1,1440/max(iw,ih))':'ih*min(1,1440/max(iw,ih))':flags=lanczos"
            with log_path.open("w", encoding="utf-8") as handle:
                run_cancellable_process([ffmpeg, "-y", "-copyts", "-ss", str(stamp), "-i", str(source), "-frames:v", "1", "-vf", f"showinfo,{scale}", str(temporary)], 90, cancel_event, stderr_handle=handle)
            pts = frame_pts_from_log(log_path.read_text(encoding="utf-8", errors="replace"))
            if not pts or not temporary.is_file():
                continue
            actual = pts[0]
            target = directory / f"frame-{key}-{round(actual * 1000):09d}.jpg"
            os.replace(temporary, target)
            relative = target.relative_to(root).as_posix()
            index[key] = relative
            AnalysisJobManager._write(index_path, index)
        actual_match = re.search(r"-(\d{9})\.jpg$", target.name)
        actual_time = int(actual_match.group(1)) / 1000 if actual_match else stamp
        records.append({"image": target.relative_to(root).as_posix(), "time": actual_time, "requestedTime": stamp, "phase": "manual-review", "relation": "user-selected-window"})
    scorer = __import__("dish_images").LocalFrameScorer(root)
    profiles = scorer.score_frames(workdir, [item["image"] for item in records], progress_callback, lambda: check_cancelled(cancel_event))
    unique = []
    for item in records:
        profile = profiles.get(item["image"], {})
        phash = profile.get("phash")
        duplicate = any(phash and existing.get("phash") and (int(phash, 16) ^ int(existing["phash"], 16)).bit_count() <= 7 for existing in unique)
        if not duplicate:
            unique.append({**item, **profile})
    return {"videoId": video_id, "startTime": start, "endTime": end, "frames": unique[:12]}


def run_media(url: str, page: str, workdir: Path, progress_callback=None, cancel_event=None) -> dict:
    result = {
        "status": "not-run", "transcript": "", "transcriptEngine": "", "transcriptSegments": [],
        "subtitle": {"status": "unavailable", "source": "", "language": "", "cues": [], "warnings": []},
        "screenshots": [], "frameTimes": {}, "frameCoverage": {}, "ocr": [], "dishCandidates": [], "filteredMentions": [], "warnings": [],
    }
    workdir.mkdir(parents=True, exist_ok=True)
    def progress(stage, message):
        check_cancelled(cancel_event)
        if progress_callback:
            progress_callback(stage, message)

    ffmpeg = ffmpeg_path()
    streams = media_streams(page, url)
    video_stream_url, audio_url = streams["videoUrl"], streams["audioUrl"]
    progress("subtitle", "正在读取 B 站字幕轨道")
    subtitle = fetch_bilibili_subtitles(page, url, workdir)
    result["subtitle"] = subtitle
    result["warnings"].extend(subtitle.get("warnings", []))
    danmaku = {"status": "disabled", "comments": [], "text": "", "warnings": []}
    audio = workdir / "audio.m4s"
    progress("audio", "正在准备本地音轨")
    if not audio.exists() and not download_url(audio_url, audio, cancel_event, backup_urls=streams.get("audioBackupUrls")):
        result["warnings"].append("无法下载 B 站音频流；可能需要稍后重新获取页面")
    wav = workdir / "audio.wav"
    if ffmpeg:
        if audio.exists() and not wav.exists():
            try:
                run_cancellable_process([ffmpeg, "-y", "-i", str(audio), "-ac", "1", "-ar", "16000", str(wav)], 600, cancel_event)
            except AnalysisCancelled:
                raise
            except (OSError, subprocess.SubprocessError) as exc:
                result["warnings"].append(f"音频解码失败：{exc}")
        progress("transcription", "正在复用已有转写或本地 Whisper 模型")
        text, engine, warnings, timed_segments = transcribe_timed(wav, workdir)
        result.update({"transcript": text, "transcriptEngine": engine, "transcriptSegments": timed_segments, "warnings": result["warnings"] + warnings})
    else:
        text, engine, warnings, timed_segments = transcribe_timed(wav, workdir)
        result.update({"transcript": text, "transcriptEngine": engine, "transcriptSegments": timed_segments, "warnings": result["warnings"] + warnings})
        result["warnings"].append("未安装 ffmpeg/imageio-ffmpeg，无法处理音频")

    video = workdir / "video.m4s"
    local_video_info = inspect_video(video, ffmpeg, decode_frame=True) if ffmpeg and video.is_file() else None
    upgrade_video = should_upgrade_video(streams, local_video_info)
    video_download_diagnostic = {}
    if ffmpeg and video_stream_url and (not local_video_info or upgrade_video):
        progress("video-download", "正在获取并验证可用清晰度的视频流")
        downloaded = download_url(video_stream_url, video, cancel_event,
                                  validator=lambda path: inspect_video(path, ffmpeg, decode_frame=True) is not None,
                                  diagnostic=video_download_diagnostic, backup_urls=streams.get("videoBackupUrls"))
        if not downloaded and video_download_diagnostic.get("code") in {"http-403", "http-410"}:
            progress("video-download", "播放地址已拒绝访问，正在刷新一次地址")
            try:
                streams = media_streams(fetch_html(url), url)
                previous_attempts = list(video_download_diagnostic.get("attempts", []))
                downloaded = download_url(streams["videoUrl"], video, cancel_event,
                                          validator=lambda path: inspect_video(path, ffmpeg, decode_frame=True) is not None,
                                          diagnostic=video_download_diagnostic, backup_urls=streams.get("videoBackupUrls"))
                video_download_diagnostic["previousAttempts"] = previous_attempts
                video_download_diagnostic["refreshedPlayback"] = True
            except AnalysisCancelled:
                raise
            except Exception as error:
                video_download_diagnostic["refreshErrorType"] = type(error).__name__
        if not downloaded:
            result["warnings"].append(f"B 站视频流下载失败（{video_download_diagnostic.get('code', 'unknown')}）；保留原素材并尝试处理现有可解码视频。")
        else:
            local_video_info = inspect_video(video, ffmpeg)
        AnalysisJobManager._write(workdir / "media-download.json", video_download_diagnostic)
    result["mediaDownload"] = video_download_diagnostic
    if local_video_info:
        local_short_edge = min(local_video_info["width"], local_video_info["height"])
        quality_note = "" if local_short_edge >= 720 else f"当前源视频短边仅 {local_short_edge}px，低于 720px 目标；截图保留原始清晰度，不会放大冒充高清。"
        if quality_note:
            result["warnings"].append(quality_note)
        digest = source_digest(video, cancel_event)
        manifest = {
            "videoId": _video_bvid(page, url), "cid": streams.get("cid", ""),
            "streamId": streams.get("videoId"), "streamWidth": streams.get("width"),
            "streamHeight": streams.get("height"), "streamCodec": streams.get("codec", ""),
            "width": local_video_info["width"], "height": local_video_info["height"],
            "duration": local_video_info["duration"], "bytes": video.stat().st_size,
            "mtimeNs": video.stat().st_mtime_ns, "sha256": digest,
            "resolutionStatus": "preferred" if local_short_edge >= 720 else "fallback",
            "qualityNote": quality_note,
        }
        AnalysisJobManager._write(workdir / "media-info.json", manifest)
        result["media"] = manifest
    if ffmpeg and local_video_info:
        result["screenshots"], result["frameTimes"] = timeline_evidence_frames(workdir, ffmpeg, cancel_event, progress_callback, digest)
    elif not ffmpeg:
        result["warnings"].append("缺少 FFmpeg，无法下载校验视频或读取关键帧。")
    else:
        result["warnings"].append("本地没有可解码的视频素材，跳过关键帧；请检查 B 站登录状态和网络。")
    result["frameCoverage"] = frame_coverage(result["frameTimes"], local_video_info.get("duration") if local_video_info else None)
    progress("ocr", "正在读取烧录字幕和画面文字")
    ocr = run_ocr(result["screenshots"], workdir, cancel_event, progress_callback, "ocr-timeline-result.json", result["frameTimes"])
    focused_frames = focused_evidence_frames(workdir, ffmpeg, result.get("transcriptSegments", []), ocr.get("items", []), cancel_event, progress_callback, subtitle.get("cues", []), result.get("media", {}).get("sha256"))
    if focused_frames:
        try:
            focused_times = json.loads((workdir / "evidence-frame-times.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            focused_times = {}
        progress("evidence-ocr", "正在复核报菜和报价附近的画面文字")
        focused_ocr = run_ocr(focused_frames, workdir, cancel_event, progress_callback, "ocr-focus-result.json", focused_times)
        ocr = {**ocr, "items": [*ocr.get("items", []), *focused_ocr.get("items", [])], "warnings": [*ocr.get("warnings", []), *focused_ocr.get("warnings", [])]}
        result["screenshots"].extend(focused_frames)
        for image in focused_frames:
            if image in focused_times:
                result["frameTimes"][image] = focused_times[image]
    frame_height = scaled_frame_height(result.get("media", {}))
    ocr_comments = [
        {"time": item.get("time"), "text": line.get("text", ""), "image": item.get("image", ""),
         "source": "ocr", "box": line.get("box"), "score": line.get("score"), "frameHeight": frame_height}
        for item in ocr.get("items", []) for line in item.get("subtitleLines", [])
    ]
    dish_ocr_comments = ocr_comments
    excluded_small_ocr_lines = len(ocr_comments) - len(dish_ocr_comments)
    from dish_evidence import subtitle_alignment
    subtitle = subtitle_alignment(subtitle, ocr_comments)
    result["subtitle"] = subtitle
    result["warnings"] = [*result["warnings"], *[warning for warning in subtitle.get("warnings", []) if warning not in result["warnings"]]]
    # 弹幕不属于视频内容，不能参与菜名、价格或评价候选；仅保留烧录字幕 OCR。
    all_comments = ocr_comments
    timed_segments = result.get("transcriptSegments", [])
    # 先把全局关键帧传给候选提取；如果后面能访问视频流，再按精确时间
    # 生成 candidate-frames 覆盖它。即使视频流过期，候选也仍有可点击图片。
    candidate_data = candidates_from_text(
        result["transcript"],
        dish_ocr_comments,
        result["screenshots"],
        timed_segments,
        subtitle.get("cues", []) if subtitle.get("usableForDishes") else [],
        return_metadata=True,
    )
    result["dishCandidates"] = candidate_data.get("candidates", [])
    result["filteredMentions"] = candidate_data.get("filteredMentions", [])
    result["speechClues"] = candidate_data.get("speechClues", [])
    result["candidateAudit"] = candidate_data.get("candidateAudit", {})
    result["candidateAudit"]["excludedSmallOcrLines"] = excluded_small_ocr_lines
    from dish_evidence import reconcile_subtitle_ocr_name_variants
    result["dishCandidates"], subtitle_ocr_conflicts = reconcile_subtitle_ocr_name_variants(result["dishCandidates"])
    ocr["dishCaptionLines"] = len(dish_ocr_comments)
    ocr["excludedSmallTextLines"] = excluded_small_ocr_lines
    visible_candidates = []
    subtitle_name_normalizations = 0
    subtitle_ocr_unconfirmed = 0
    for candidate in result["dishCandidates"]:
        if "bilibili-subtitle" in candidate.get("evidenceSource", "") and not candidate.get("subtitleOcrMismatch"):
            match = prepare_subtitle_candidate_for_review(candidate, ocr_comments)
            if match == "normalized":
                subtitle_name_normalizations += 1
            elif match == "none":
                subtitle_ocr_unconfirmed += 1
        visible_candidates.append(candidate)
    result["dishCandidates"] = visible_candidates
    result["candidateAudit"]["accepted"] = len(visible_candidates)
    result["candidateAudit"]["subtitleNameNormalizations"] = subtitle_name_normalizations
    result["candidateAudit"]["subtitleOcrUnconfirmed"] = subtitle_ocr_unconfirmed
    if subtitle_name_normalizations:
        result["warnings"].append(f"{subtitle_name_normalizations} 条字幕菜名已根据同时间重复烧录字幕校正完整名称，原文仍保留供核对。")
    if subtitle_ocr_unconfirmed:
        result["warnings"].append(f"{subtitle_ocr_unconfirmed} 条对齐字幕候选没有逐字 OCR 复现，已保留为未预选人工核对项。")
    result["storeCandidates"] = store_candidates(result["transcript"], all_comments, timed_segments)
    result["locationCandidates"] = address_candidates(result["transcript"], all_comments, timed_segments)
    result["reviewCandidates"] = review_candidates(result["transcript"], all_comments, timed_segments)
    from dish_images import LocalFrameScorer, select_presentation_images
    scorer = LocalFrameScorer(workdir.parent.parent)
    images = list(dict.fromkeys([*result["screenshots"], *[entry["image"] for candidate in result["dishCandidates"] for entry in candidate.get("imageCandidates", []) if entry.get("image")]]))
    profiles = scorer.score_frames(workdir, images, progress_callback, lambda: check_cancelled(cancel_event))
    result["dishCandidates"] = select_presentation_images(result["dishCandidates"], result["frameTimes"], profiles)
    from dish_evidence import merge_ambiguous_ocr_name_variants
    result["dishCandidates"], ocr_name_conflicts = merge_ambiguous_ocr_name_variants(result["dishCandidates"])
    # Structural tiering needs both halves: the geometry of the price tables in
    # the OCR boxes, and the frame profiles attached above. This is the only
    # point in the pipeline where both are known, so the final tier is decided
    # here rather than inside the extractor.
    from dish_table import aggregate as table_windows, extract as table_frames, price_rows
    from dish_tier import TIERS_VERSION, settle
    window_records = source_items(result["transcript"], dish_ocr_comments, timed_segments,
                                  subtitle.get("cues", []) if subtitle.get("usableForDishes") else [])
    tables = table_windows(table_frames(window_records, frame_height)) if frame_height else []
    tier_tally = {"candidate": 0, "structure-only": 0, "narrative": 0, "unresolved": 0}
    for candidate in result["dishCandidates"]:
        bucket, _ = settle(candidate, tables, frames_scored=bool(profiles))
        tier_tally[bucket] += 1
    result["priceTables"] = price_rows(tables)
    result["tierSummary"] = {"version": TIERS_VERSION, "counts": tier_tally, "windows": len(tables)}
    result["candidateAudit"]["tierSummary"] = result["tierSummary"]
    total_ocr_name_conflicts = subtitle_ocr_conflicts + ocr_name_conflicts
    result["candidateAudit"]["ocrNameConflicts"] = total_ocr_name_conflicts
    result["candidateAudit"]["accepted"] = len(result["dishCandidates"])
    if total_ocr_name_conflicts:
        result["candidateAudit"]["status"] = "review-required"
        result["warnings"].append(f"{total_ocr_name_conflicts} 条候选存在相近 OCR 菜名异读，已合并为待人工确认项。")
    result["visualRanking"] = {"engine": "local-yunet", "ready": scorer.detector is not None, "message": scorer.error, "manualReviewRequired": True}
    if scorer.error:
        result["warnings"].append(scorer.error)
    result["ocr"] = ocr
    result["danmaku"] = {"status": danmaku.get("status"), "count": len(danmaku.get("comments", [])), "text": danmaku.get("text", ""), "warnings": danmaku.get("warnings", [])}
    result["warnings"].extend(danmaku.get("warnings", []))
    result["warnings"].extend(ocr.get("warnings", []))
    # 字幕是主证据；OCR/Whisper 缺失时仍可完成字幕 + 画面分析。
    result["scanComplete"] = bool(result["frameCoverage"].get("complete") and ocr.get("status") == "ok" and ocr.get("processedFrames") == ocr.get("inputFrames") and ocr.get("processedFrames", 0) > 0)
    result["status"] = "media-analyzed" if result["scanComplete"] else "partial" if result["screenshots"] or ocr.get("items") else "media-unavailable"
    return result


def filter_store_and_location_candidates(candidates, filtered_mentions, fields, root):
    kept, rejections = [], []
    filtered = list(filtered_mentions)
    store_name = normalize_dish_name(fields.get("name", ""))
    for candidate in candidates:
        name = candidate.get("name", "")
        if is_location_name_candidate(name, fields):
            reason, message = "location-name-not-dish", "店铺所在省市名不是菜品"
        elif store_name and normalize_dish_name(name) == store_name:
            quote = candidate.get("price") is not None and bool(candidate.get("priceEvidence")) and not candidate.get("priceConflict")
            close_up = any(
                isinstance(image, dict) and image.get("image")
                and image.get("relation") == "visible-text"
                and image.get("inCurrentPresentation")
                and image.get("kind") == "detail-candidate"
                and (root / image["image"]).is_file()
                for image in candidate.get("imageCandidates", [])
            )
            if quote or close_up:
                kept.append({**candidate, "reviewTier": "clue", "autoSelectable": False, "selected": False,
                             "manualReviewRequired": True,
                             "reviewReasons": [*(candidate.get("reviewReasons") or []), "store-name-dish-review"]})
                continue
            reason, message = "store-name-not-dish", "视频标题店名需要独立报价或菜品特写"
        else:
            kept.append(candidate)
            continue
        filtered.append({"name": name, "reason": reason, "text": message})
        rejections.append({"name": name, "reason": reason})
    return kept, filtered, rejections


def read_analysis_result(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def analyze_video(video: dict, root: Path | None = None, progress_callback=None, cancel_event=None) -> dict:
    def progress(stage, message):
        check_cancelled(cancel_event)
        if progress_callback:
            progress_callback(stage, message)

    root = root or Path.cwd()
    url = video.get("url", "")
    video_id = str(video.get("id") or "unknown")
    workdir = root / "analysis-work" / video_id
    cache_file = workdir / "result.json"
    review_file = root / "analysis-results" / f"{video_id}.json"
    saved = read_analysis_result(cache_file)
    review_copy = read_analysis_result(review_file)
    if not saved:
        saved = review_copy
    parts = fingerprint_parts(root)
    fingerprint = analysis_fingerprint(root, parts)
    local_video = workdir / "video.m4s"
    if not video.get("forceAnalysis") and (saved.get("analysisComplete") or review_copy.get("analysisComplete")) and local_video.is_file():
        digest = source_digest(local_video, cancel_event)
        # The review copy may contain curated candidates newer than the working cache.
        for candidate in (review_copy, saved):
            if reusable_result(candidate, workdir, fingerprint, digest, cancel_event):
                break
        else:
            candidate = None
    else:
        candidate = None
    if candidate is not None:
        subtitle = candidate.get("subtitle") or {}
        reason = subtitle_refresh_reason(subtitle, subtitle_cache_policy())
        if reason and candidate["ocr"].get("items"):
            from refresh_cached_subtitles import refresh_result
            progress("subtitle", "正在复用烧录字幕 OCR，仅重读 B 站字幕轨道")
            # Review tools can curate analysis-results independently of the
            # working copy. Replay against what the reviewer actually sees.
            review_base = candidate
            review_subtitle = review_base.get("subtitle") or {}
            if review_subtitle.get("usableForDishes") and subtitle_language_is_chinese(review_subtitle):
                return review_base
            refreshed, outcome = refresh_result(root, video_id, review_base)
            check_cancelled(cancel_event)
            if refreshed is not None:
                AnalysisJobManager._write(cache_file, refreshed)
                AnalysisJobManager._write(workdir / "subtitle.json", refreshed["subtitle"])
                return refreshed
            return {**review_base, "warnings": [*review_base.get("warnings", []),
                                                f"字幕刷新未通过（{outcome['status']}），已保留原分析候选。"]}
        return candidate
    local_audio = workdir / "audio.m4s"
    page = ""
    page_error = ""
    # 即使本地已有媒体，也要重新读取页面以取得 cid、B 站字幕轨道和最新播放地址；
    # 页面失败时仍允许继续使用本地音视频缓存。
    if url:
        try:
            progress("metadata", "正在读取 B 站标题、说明和视频信息")
            page = fetch_html(url)
        except Exception as exc:
            page_error = str(exc)
    if not page and not (local_video.is_file() or local_audio.is_file()):
        fields = title_fields(video.get("title", ""), root)
        reason = page_error or "无法读取 B 站页面，且本地没有可复用媒体文件。"
        return {"analysisVersion": ANALYSIS_VERSION, "video": video, "fields": fields, "description": "", "subtitle": saved.get("subtitle", {"status": "unavailable", "source": "", "cues": [], "warnings": []}), "transcript": {"status": "page-failed", "text": "", "reason": reason}, "screenshots": [], "dishCandidates": [], "filteredMentions": [], "storeCandidates": ([title_store_candidate(video.get("title", ""), fields)] if title_store_candidate(video.get("title", ""), fields) else []), "locationCandidates": saved.get("locationCandidates", []), "warnings": [reason], "needsManual": ["具体地址", "菜品名称、价格和菜品截图", "整体评价", "坐标"], "source": "title-and-local-cache", "analysisComplete": False}
    title = meta(page, "og:title") or video.get("title", "") or (saved.get("video") or {}).get("title", "")
    title = re.sub(r"\s*[_｜|·-]?\s*哔哩哔哩(?:_bilibili)?\s*$", "", title, flags=re.I).strip() or video.get("title", "")
    description = meta(page, "description", "name")
    title = title or video.get("title", "")
    fields = title_fields(title, root)
    media = run_media(url, page, workdir, progress, cancel_event)
    dish_candidates, filtered_mentions, candidate_rejections = filter_store_and_location_candidates(
        media.get("dishCandidates", []), media.get("filteredMentions", []), fields, root
    )
    store_candidates = list(media.get("storeCandidates", []))
    title_candidate = title_store_candidate(title, fields)
    if title_candidate and not any(item.get("name") == title_candidate.get("name") for item in store_candidates):
        store_candidates.insert(0, title_candidate)
    result = {
        "analysisVersion": ANALYSIS_VERSION,
        "analysisFingerprint": fingerprint,
        "analysisFingerprintParts": parts,
        "video": {**video, "title": title, "cover": meta(page, "og:image") or video.get("cover", "")},
        "fields": fields,
        "description": description,
        "subtitle": media.get("subtitle", {"status": "unavailable", "source": "", "cues": [], "warnings": []}),
        "transcript": {"status": media.get("status"), "engine": media.get("transcriptEngine", ""), "text": media.get("transcript", ""), "segments": media.get("transcriptSegments", []), "reason": "语音转写和关键帧均为候选，地址/菜名/价格请人工核对。"},
        "screenshots": media.get("screenshots", []),
        "frameTimes": media.get("frameTimes", {}),
        "frameCoverage": media.get("frameCoverage", {}),
        "media": media.get("media", {}),
        "mediaDownload": media.get("mediaDownload", {}),
        "visualRanking": media.get("visualRanking", {}),
        "dishCandidates": dish_candidates,
        "priceTables": media.get("priceTables", []),
        "tierSummary": media.get("tierSummary", {}),
        "speechClues": media.get("speechClues", []),
        "candidateAudit": {
            **media.get("candidateAudit", {}),
            "accepted": len(dish_candidates),
            "rejected": [*(media.get("candidateAudit", {}).get("rejected", [])), *candidate_rejections],
        },
        "filteredMentions": filtered_mentions,
        "storeCandidates": store_candidates,
        "locationCandidates": media.get("locationCandidates", []),
        "reviewCandidates": media.get("reviewCandidates", []),
        "danmaku": media.get("danmaku", {"status": "not-run", "count": 0, "text": "", "warnings": []}),
        "ocr": media.get("ocr", []),
        "warnings": media.get("warnings", []),
        "needsManual": ["具体地址", "菜品名称、价格和菜品截图", "整体评价", "坐标"],
        "published": False,
        "source": "bilibili-page-audio-whisper-keyframes",
        "stageStatus": {
            "subtitle": "completed" if media.get("subtitle", {}).get("status") == "ok" else media.get("subtitle", {}).get("status", "unavailable"),
            "speech": "completed" if media.get("transcript") else media.get("transcriptEngine") or "unavailable",
            "ocr": media.get("ocr", {}).get("status", "not-run"),
            "frames": "completed" if media.get("screenshots") else "unavailable",
        },
    }
    for candidate in result["dishCandidates"]:
        key = candidate.get("dedupKey") or f"{candidate.get('baseName', candidate.get('name', ''))}|{candidate.get('variant', '')}"
        candidate["candidateId"] = hashlib.sha256(f"{video_id}\0{key}".encode("utf-8")).hexdigest()[:20]
    # The published list: only the dishes the blogger ate, each with a picture and
    # the sentence he said about it. Derived here because the shop name (needed
    # for the 招牌菜 bonus) only exists once the title has been parsed. The
    # extraction fingerprint deliberately does not include these rules - the list
    # is recomputable from the cache in seconds, so a rule change must not force
    # a re-download of 181 videos.
    try:
        from dish_images import LocalFrameScorer
        from dish_pick import PICK_VERSION, harvest_data
        automatic = [item for item in result["dishCandidates"] if not item.get("manualReviewRequired")]
        picked, _, _ = harvest_data({**result, "dishCandidates": automatic}, shop=fields.get("name", ""),
                                    scorer=LocalFrameScorer(root), workdir=workdir)
        result["pickedDishes"] = picked
        result["pickedSummary"] = {
            "version": PICK_VERSION,
            "count": len(picked),
            "publishable": sum(1 for row in picked if row.get("publishable")),
            "needsReview": sum(1 for row in picked if row.get("publishNeedsReview")),
        }
    except Exception as error:  # noqa: BLE001 - a broken picker must not lose the analysis
        result["pickedDishes"] = []
        result["pickedSummary"] = {"version": "failed", "error": f"{type(error).__name__}: {error}"}
        result["warnings"].append(f"菜品收敛失败：{type(error).__name__}: {error}")
    result["analysisComplete"] = bool(media.get("scanComplete"))
    result["analysisLevel"] = "subtitle-and-ocr" if result["analysisComplete"] and result.get("subtitle", {}).get("usableForDishes") else "ocr-only" if result["analysisComplete"] else "partial"
    # §0.2.30：漏菜自检——跨行价格关联宁可漏也不误伤，所以每次分析完主动扫一遍可疑漏菜，
    # 记进 crossLineAudit 并在 warnings 里提示，让人在核对界面就能看到。只报告，不改数据。
    try:
        from cross_line_audit import audit_cross_line_prices
        # 已发布菜名：用于排除「已发布菜的 OCR 变体」（如「东西拼老上海熏鱼」vs「老上海熏鱼」）
        published_names = set()
        try:
            _pub = json.loads((Path(root) / "data" / "restaurants.json").read_text(encoding="utf-8-sig"))
            _rows = _pub["restaurants"] if isinstance(_pub, dict) and "restaurants" in _pub else _pub
            for _r in _rows:
                if _r.get("sourceVideoId") == video.get("id"):
                    published_names = {str(d.get("name") or "").strip() for d in (_r.get("dishes") or [])}
                    break
        except (OSError, ValueError, TypeError, KeyError):
            pass
        audit = audit_cross_line_prices(result["dishCandidates"],
                                        (result.get("ocr") or {}).get("items") or [],
                                        published_names)
        result["crossLineAudit"] = audit
        if audit["count"]:
            names = "、".join(x["name"] for x in audit["suspected"][:5])
            more = "等" if audit["count"] > 5 else ""
            result["warnings"].append(
                f"漏菜自检：{audit['count']} 条候选附近有价格行但没关联上（{names}{more}），请人工核对"
            )
    except Exception as error:      # noqa: BLE001 - 自检失败不能影响分析
        result["crossLineAudit"] = {"suspected": [], "count": 0, "error": f"{type(error).__name__}: {error}"}
    revision_payload = {"analysisVersion": result["analysisVersion"], "analysisFingerprint": fingerprint,
                        "frameCount": len(result["screenshots"]),
                        "candidates": [(item.get("candidateId"), item.get("sourceTime")) for item in result["dishCandidates"]]}
    result["analysisRevision"] = hashlib.sha256(json.dumps(revision_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    workdir.mkdir(parents=True, exist_ok=True)
    if result["analysisComplete"] or result["screenshots"] or result["ocr"].get("items"):
        AnalysisJobManager._write(cache_file, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--output", default="analysis.json")
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    output = analyze_video({"url": args.url, "id": Path(urlparse(args.url).path).name, "title": "", "cover": ""}, Path(args.root).resolve())
    Path(args.output).write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
