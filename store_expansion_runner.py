"""Check uploads, public video clues and point-of-interest records in resumable batches."""
from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPException
import json
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from analysis_jobs import AnalysisCancelled, timestamp
import bilibili_client as bili
import store_expansion as catalog

MID = 544336675
PAGE_SIZE = 30
PILOT = (
    "BV1KtWM68EvG", "BV1R9476VEtY", "BV1Ht4F6MEgg", "BV1vPsd65E6n", "BV1CXHK62EUi",
    "BV1xYnv6FEU7", "BV1pCuH6dEGZ", "BV1Wm3S6CEy2", "BV11pPDz5EnK", "BV1EmDSBwEzp",
    "BV1oejizXEuw", "BV1Fvei6RE54",
)
ADDRESS_TAG = re.compile(r"(?:^|[\n。；])\s*(?:本期)?(?:店名|店铺(?:名|名称)?|门店|餐厅名称|地址|店铺地址|门店地址|本期探店|定位)\s*[：:]\s*([^\n。；]{2,140})")
COMMENT_PROMPT = re.compile(r"店名|店铺|地址|定位|门牌|总店|分店|[街路巷道]\s*\d+|导航|指路")
OTHER_SHOP = re.compile(r"建议|推荐(?:去|探|一下|你)|下次|没(?:有)?去|不是这家|没拍|不如|应该去|探一下")
FOOD_ONLY = re.compile(r"^[\u3400-\u9fff]{0,4}(?:包子|鸭肝|螺蛳粉|鸡饭|牛肉面|炸酱面|牛棒骨|沙虫|麻辣烫|杂炣|羊汤|羊肉汤|鹅王|牛料|烤肉|火锅|砂锅|饺子|烧麦|烤鸭|拉面|凉皮|肉饼|面|菜)$")
CHAIN = re.compile(r"超意兴|肯德基|麦当劳|海底捞|必胜客|萨莉亚|全聚德|瑞幸|星巴克|广顺兴|杨国福|张亮|贾三|巴奴|蜜雪冰城|老乡鸡|小放牛")
STOP_CODES = {-101, -111, -352, -412, -509, 401, 403, 412, 429}
UNAVAILABLE = {-404, 62002, 62004, 62012, 404}


class BilibiliPaused(RuntimeError):
    pass


class AddressProviderError(RuntimeError):
    pass


class AddressProviderBlocked(AddressProviderError):
    pass


def error_code(error):
    return getattr(error, "code", None)


def stop_bili(error):
    return error_code(error) in STOP_CODES or any(s in str(error) for s in ("登录状态失效", "要求验证", "Cookie"))


class Bilibili:
    def __init__(self, cancel):
        self.cancel = cancel
        self.last_request = 0
        self.nav = None

    def ensure_login(self):
        if self.nav is None:
            if not bili.get_cookie():
                raise BilibiliPaused("尚未设置 B 站 Cookie。")
            self.nav = self.call("/x/web-interface/nav")
            if self.nav.get("isLogin") is not True:
                raise BilibiliPaused("B 站登录失效，请使用本机工具更新 Cookie。")

    def call(self, path, params=None, signed=False):
        if signed:
            self.ensure_login()
        for attempt in range(3):
            if self.cancel.wait(max(0, 2 - (monotonic() - self.last_request))):
                raise AnalysisCancelled("已停止地址查证，保留断点。")
            signed_params = bili.sign_params(params, self.nav.get("wbi_img", {})) if signed else params
            self.last_request = monotonic()
            try:
                return bili.api_json(path, signed_params)
            except bili.BilibiliError as error:
                if stop_bili(error):
                    raise BilibiliPaused(str(error)) from None
                if attempt == 2 or not ("连接 B 站失败" in str(error) or error_code(error) in {500, 502, 503, 504}):
                    raise


def inventory(root, doc, network, save, progress, cancel, refresh=False):
    state = doc["inventory"]
    if state.get("status") == "complete" and not refresh:
        return
    previous_pages = state.get("pages", {}) if state.get("status") != "complete" else {}
    state.update(status="running", pages=previous_pages, failedPage=None, error="")
    save()
    try:
        page = 1
        recheck_through = 2
        while page <= 200:
            if cancel.is_set():
                raise AnalysisCancelled("已停止投稿盘点，保留断点。")
            if page > recheck_through and str(page) in state["pages"]:
                page += 1
                continue
            progress("投稿盘点", f"读取 B 站投稿第 {page} 页")
            response = network.call("/x/space/wbi/arc/search", {
                "mid": MID, "pn": page, "ps": PAGE_SIZE, "order": "pubdate",
                "platform": "web", "order_avoided": "true",
            }, signed=True)
            info, rows = response.get("page") or {}, (response.get("list") or {}).get("vlist")
            count = info.get("count")
            if (not isinstance(count, int) or count < 1 or not isinstance(rows, list) or
                    info.get("pn") != page or info.get("ps") != PAGE_SIZE or
                    any(not isinstance(r, dict) or not bili.VIDEO_ID.fullmatch(str(r.get("bvid", ""))) for r in rows)):
                raise ValueError("投稿分页结构不完整")
            expected = min(PAGE_SIZE, max(count - (page - 1) * PAGE_SIZE, 0))
            if len(rows) != expected:
                raise ValueError(f"第 {page} 页预期 {expected} 条，实际 {len(rows)} 条")
            ids = [r["bvid"] for r in rows]
            previous = state["pages"].get(str(page))
            if (previous and previous.get("ids") != ids) or state.get("reportedTotal") not in (None, count):
                # A shifted boundary invalidates later cached pages.
                state["pages"] = {k: v for k, v in state["pages"].items() if int(k) < page}
                if page > 1 and state.get("reportedTotal") != count:
                    state["pages"] = {}
                    page = 1
                    state["reportedTotal"] = count
                    save()
                    continue
            state["reportedTotal"] = count
            now = timestamp()
            catalog.merge_rows(doc, rows, "bilibili/uploads", now, catalog.regions(root))
            catalog.apply_expansion_exclusions(root, doc)
            state["pages"][str(page)] = {"ids": ids, "checkedAt": now}
            total_pages = (count + PAGE_SIZE - 1) // PAGE_SIZE
            state["liveUnique"] = len({bv for p, record in state["pages"].items() if int(p) <= total_pages for bv in record["ids"]})
            state["updatedAt"] = now
            save()
            if page >= total_pages:
                break
            page += 1
        if state["liveUnique"] != state["reportedTotal"] or len(state["pages"]) != total_pages:
            raise ValueError("分页重叠或遗漏，请重新核对投稿分页")
        state.update(status="complete", failedPage=None)
    except (BilibiliPaused, AnalysisCancelled, bili.BilibiliError, ValueError) as error:
        status = "paused" if isinstance(error, BilibiliPaused) else "interrupted"
        state.update(status=status, failedPage=page, error=str(error), updatedAt=timestamp())
        save()
        raise
    save()


def get_metadata(network, row):
    data = network.call("/x/web-interface/view", {"bvid": row["id"]})
    if data.get("bvid") != row["id"] or (data.get("owner") or {}).get("mid") != MID:
        raise ValueError("视频编号或作者与投稿清单不符")
    return {"aid": data["aid"], "description": catalog.clean(data.get("desc"), 5000),
            "parts": [catalog.clean(p.get("part"), 180) for p in (data.get("pages") or []) if isinstance(p, dict)],
            "pages": [{"part": p.get("part"), "cid": p.get("cid"), "page": p.get("page")}
                      for p in (data.get("pages") or []) if isinstance(p, dict)],
            "checkedAt": timestamp()}


def replies(network, row, order):
    aid = row["metadata"]["aid"]
    data = network.call("/x/v2/reply/wbi/main", {
        "oid": aid, "type": 1, "mode": order, "pagination_str": '{"offset":""}',
        "plat": 1, "web_location": 1315875,
    }, signed=True)
    upper = data.get("upper") or {}
    top = data.get("top") or {}
    pinned = [*(data.get("top_replies") or []), *(x for x in (upper.get("top"), top.get("upper"), top.get("admin")) if x)]
    source = data.get("replies")
    control = data.get("control") or {}
    if source is None and control.get("input_disable"):
        return [], "closed"
    if source is None and "cursor" in data:
        return [], "empty"
    if not isinstance(source, list):
        raise ValueError("评论返回格式不完整")
    rows = {}
    for comment in [*pinned, *source[:20]]:
        if not isinstance(comment, dict):
            continue
        result = comment_record(comment, row["id"], order, comment in pinned)
        if result:
            rows[result["id"]] = result
    return list(rows.values()), "read" if rows else "empty"


def comment_record(comment, bv, order, pinned=False, parent=None):
    key = str(comment.get("rpid_str") or comment.get("rpid") or "")
    message = (comment.get("content") or {}).get("message")
    if not key.isdecimal() or not isinstance(message, str) or not message.strip():
        return None
    result = {"id": key, "text": message, "created": comment.get("ctime"), "readAt": timestamp(),
              "url": catalog.video_url(bv) + f"#reply{key}", "order": order, "pinned": pinned,
              "uploader": str(comment.get("mid")) == str(MID), "parent": parent, "replyCount": comment.get("rcount", 0)}
    children = comment.get("replies") or []
    if not parent:
        result["replies"] = [x for child in children if isinstance(child, dict)
                             if (x := comment_record(child, bv, order, parent=key))]
    return result


def clue_lines(row):
    meta = row.get("metadata") or {}
    desc = meta.get("description", "")
    direct = [{"text": desc, "url": row["url"], "kind": "description"}] if desc else []
    direct.extend({"text": "店名：" + p, "url": row["url"] + f"?p={i}", "kind": "part"}
                  for i, p in enumerate(meta.get("parts", []), 1)
                  if p and p != row.get("title") and not p.startswith("P") and len(p) <= 55)
    comments = row.get("comments") or {}
    for comment in comments.get("rows", []):
        for c in [comment, *comment.get("replies", [])]:
            if COMMENT_PROMPT.search(c["text"]) and not OTHER_SHOP.search(c["text"]):
                direct.append({"text": c["text"], "url": c["url"], "kind": "uploader" if c["uploader"] else "comment"})
    return direct


def subtitle_address_clues(network, row):
    """Read at most one aligned Chinese track and retain only address-bearing edge cues."""
    pages = row.get("metadata", {}).get("pages") or []
    if not pages or not pages[0].get("cid"):
        return {"status": "missing-cid", "rows": []}
    data = network.call("/x/player/wbi/v2", {"bvid": row["id"], "cid": pages[0]["cid"]}, signed=True)
    subtitle = data.get("subtitle") or {}
    tracks = subtitle.get("subtitles") or []
    chinese = [s for s in tracks if str(s.get("lan", "")).startswith(("zh", "ai-zh"))]
    if not chinese:
        return {"status": "auth-required" if data.get("need_login_subtitle") or subtitle.get("need_login_subtitle") else "no-chinese-track", "rows": []}
    track = sorted(chinese, key=lambda s: str(s["lan"]).startswith("ai-"))[0]
    url = str(track.get("subtitle_url", ""))
    if url.startswith("//"):
        url = "https:" + url
    host = urlsplit(url).hostname or ""
    if not catalog.safe_url(url) or not host.endswith((".hdslb.com", ".bilibili.com", ".biliapi.net")):
        return {"status": "untrusted-subtitle-host", "rows": []}
    # Subtitle CDN requests carry no Cookie and never persist the signed URL.
    if network.cancel.wait(max(0, 2 - (monotonic() - network.last_request))):
        raise AnalysisCancelled("已停止地址查证，保留断点。")
    network.last_request = monotonic()
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as response:
        payload = json.loads(response.read(2_000_001))
    source = payload.get("body", [])
    duration = max((float(c.get("to", 0)) for c in source), default=0)
    result = []
    for cue in source:
        at, text = float(cue.get("from", 0)), catalog.clean(cue.get("content"), 250)
        if (0 <= at <= 60 or duration - 45 <= at <= duration) and COMMENT_PROMPT.search(text):
            result.append({"kind": "subtitle", "text": text, "url": row["url"] + f"?t={int(at)}"})
    return {"status": "read", "rows": result[:40]}


def local_clues(root, row):
    bv = row["id"]
    data = catalog.read(root / "analysis-results" / f"{bv}.json", {})
    if not isinstance(data, dict):
        return []
    clues = []
    for group in ("storeCandidates", "locationCandidates"):
        for item in data.get(group, [])[:8]:
            if not isinstance(item, dict) or item.get("evidenceSource") == "comment":
                continue
            at = item.get("sourceTime")
            name = catalog.clean(item.get("name"), 90)
            if name and type(at) in {int, float} and 0 <= at < 86400:
                clues.append({"text": name, "kind": "cached-video", "url": row["url"] + f"?t={int(at)}"})
    return clues


def augment_comments(network, row, cancel, progress):
    comments = row.setdefault("comments", {"rows": []})
    for mode, label in [(3, "热评"), (2, "最新评论")]:
        if label in comments:
            continue
        if mode == 2 and (comments.get("热评") in {"closed", "empty"} or
                          any(c["kind"] == "uploader" and ADDRESS_TAG.search(c["text"]) for c in clue_lines(row))):
            continue
        progress("检查评论", f"{row['title']} · {label}")
        entries, status = replies(network, row, mode)
        seen = {c["id"]: c for c in comments["rows"]}
        for entry in entries:
            if entry["id"] not in seen and (entry["pinned"] or len([c for c in seen.values() if not c["pinned"]]) < 40):
                seen[entry["id"]] = entry
        comments["rows"], comments[label] = list(seen.values()), status
    for c in [x for x in comments["rows"] if x["replyCount"] and COMMENT_PROMPT.search(x["text"]) and not OTHER_SHOP.search(x["text"])][:3]:
        if c.get("threadChecked"):
            continue
        progress("检查相关回复", row["title"])
        try:
            data = network.call("/x/v2/reply/reply", {"oid": row["metadata"]["aid"], "type": 1, "root": c["id"], "pn": 1, "ps": 10})
        except bili.BilibiliError as error:
            c["threadError"] = str(error)
            continue
        seen = {r["id"]: r for r in c.get("replies", [])}
        for child in (data.get("replies") or [])[:10]:
            item = comment_record(child, row["id"], c["order"], parent=c["id"])
            if item:
                seen[item["id"]] = item
        c.update(threadChecked=timestamp(), replies=list(seen.values()))


def parse_pois(page):
    title = re.search(r"<title\b[^>]*>([^<]*)", page, re.I)
    if title and re.search(r"访问异常|安全验证|人机验证|访问受限|访问验证|请求过于频繁", title[1]):
        raise AddressProviderBlocked("360 地图搜索要求验证，暂停该来源")
    # Use the actual POI payload rather than the surrounding search snippets.
    match = re.search(r"var list\s*=\s*(\[[\s\S]*?\]);\s*var mapOptions", page)
    if not match:
        return []
    try:
        return json.loads(match[1])
    except json.JSONDecodeError as exc:
        raise AddressProviderError("地图商户卡片无法解析") from exc


def fetch_pois(query, event):
    url = "https://www.so.com/s?" + urlencode({"q": query})
    for attempt in range(3):
        if event.wait(0.4 if not attempt else 1.5):
            raise AnalysisCancelled("已停止地址查证，保留断点。")
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "zh-CN"})
            with urlopen(request, timeout=10) as response:
                page = response.read(2_000_000).decode("utf-8", "replace")
            result = parse_pois(page)
            if not result and len(page) < 6000:
                raise AddressProviderError("地图地址来源未返回正常页面")
            return result
        except HTTPError as error:
            if error.code in {403, 412, 429}:
                raise AddressProviderBlocked(f"360 地图搜索受限（HTTP {error.code}）") from None
            if error.code not in {500, 502, 503, 504} or attempt == 2:
                raise AddressProviderError(f"地图地址来源 HTTP {error.code}") from None
        except (URLError, TimeoutError, HTTPException):
            if attempt == 2:
                raise AddressProviderError("地图地址来源连接失败") from None


def short_region(value):
    return re.sub(r"(?:壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区|省|市)$", "", value)


def match_pois(city, name, rows):
    # For a city in the video title, require that city (or district/county) in the
    # actual POI address. Same brand in multiple branches remains a conflict.
    wanted = catalog.norm(name)
    city_key = catalog.norm(short_region(city))
    exact, alternative = [], []
    for poi in rows:
        if not isinstance(poi, dict) or poi.get("category") != "catering":
            continue
        pid = str(poi.get("pguid", ""))
        title = catalog.clean(poi.get("name"), 120)
        province = short_region(catalog.clean(poi.get("province"), 30))
        actual_city = short_region(catalog.clean(poi.get("city"), 45))
        address = catalog.clean(poi.get("address"), 300)
        if not re.fullmatch(r"[0-9a-fA-F]{12,32}", pid) or not province or not actual_city or not address or not title:
            continue
        locality = any(city_key and city_key in catalog.norm(s) for s in (actual_city, poi.get("area") or "", address, province))
        if city_key and not locality:
            continue
        base = re.sub(r"[（(].*[）)]$", "", title)
        names = {catalog.norm(s) for s in (title, base, poi.get("name_wipe") or "")}
        normalized = names | {s.removeprefix(city_key) for s in names if city_key and len(s) > len(city_key)}
        if not any(wanted and (wanted in n or n in wanted) for n in normalized if len(n) >= 2):
            continue
        source = "https://map.360.cn/?pid=" + pid
        point = {"longitude": poi.get("x"), "latitude": poi.get("y"), "system": "GCJ-02", "precision": "shop", "url": source}
        state = "closed" if poi.get("suspend") in (1, "1") else ""
        record = {"name": title, "province": province, "city": city or actual_city, "address": address,
                  "coordinates": point, "locationStatus": state, "addressEvidence": {
                      "url": source, "excerpt": f"{title} · {address}", "checkedAt": timestamp()}}
        if wanted in normalized:
            exact.append(record)
        else:
            alternative.append(record)
    # Collapse only identical coordinates and addresses returned under aliases.
    def unique(items):
        by_address = {}
        for item in items:
            key = (catalog.norm(item["address"]), item["coordinates"]["longitude"], item["coordinates"]["latitude"])
            by_address[key] = item
        return list(by_address.values())
    return unique(exact), unique(alternative)


def find_from_text(row, city, aliases=()):
    results = []
    for clue in clue_lines(row):
        if clue["kind"] == "comment" and re.search(r"为您指路|课代表|本期店铺|本期门店", clue["text"]):
            for match in list(re.finditer(r"【([^】\n]{2,42})】([^\n【]{0,50})", clue["text"]))[:5]:
                name, suffix = match.groups()
                lead = suffix.strip()
                location = city
                if not city or city == "潮汕":
                    location = next((place for place in sorted(aliases, key=len, reverse=True)
                                     if len(place) >= 2 and lead.startswith(place)), city)
                results.append((location, name, {"url": clue["url"], "excerpt": "评论指路：" + match[0]}, "comment"))
        for match in ADDRESS_TAG.finditer(clue["text"]):
            field = match[0].strip().lstrip("。；")
            if re.match(r"^(?:本期)?(?:门店地址|店铺地址|地址|定位)", field):
                continue
            name = match[1].strip("《》【】 ")
            if not name or len(name) > 42 or OTHER_SHOP.search(name):
                continue
            results.append((city, name, {"url": clue["url"], "excerpt": field}, clue["kind"]))
    return results


def title_corroborates_comment(row, clue_name):
    title_name = row.get("titleName", "")
    normalized = catalog.base_name(title_name)
    return (len(normalized) >= 4 and not row.get("multiUnresolved") and not FOOD_ONLY.fullmatch(title_name)
            and normalized == catalog.base_name(clue_name))


def lookup(row, city, name, cancel, progress, fetch, cache):
    query = " ".join(filter(None, (city, name)))
    if query not in cache:
        progress("核对门店地址", f"{row['title']} · {query}")
        try:
            matches, alternatives = match_pois(city, name, fetch(query, cancel))
        except AddressProviderError as error:
            # This does not describe the restaurant. Leave it eligible for a retry,
            # while allowing the video evidence pass to finish.
            row["mapLookupDeferred"] = str(error)
            return {"exact": [], "similar": []}
        cache[query] = {"exact": matches[:10], "similar": alternatives[:8], "checkedAt": timestamp()}
    return cache[query]


def process_video(root, row, network, cancel, progress, places, fetch, phase):
    bv, title, city, name = row["id"], row.get("title", ""), row.get("city", ""), row.get("titleName", "")
    multi = bool(catalog.MULTI.search(title)) or row.get("status") == "multi"
    row["multiUnresolved"] = multi
    identity = {"url": row["url"], "excerpt": title}
    cache = row.setdefault("lookups", {})
    found = []
    if phase == "map-recheck":
        # Older empty results may have come from a verification page.
        for query, result in list(cache.items()):
            if not result.get("exact") and not result.get("similar"):
                del cache[query]
        row.pop("mapLookupDeferred", None)
    # Distinctive title in a named city; generic dishes and chains require stronger video clues.
    city_ok = city and city not in catalog.OVERSEAS and city not in {"潮汕", "广东", "贵州", "广西", "云南", "四川", "河北", "河南", "山东", "山西", "东北"}
    name_ok = 3 <= len(name) <= 40 and not FOOD_ONLY.fullmatch(name) and not CHAIN.search(name)
    if phase in {"title", "map-recheck"} and name_ok and city_ok and not multi and ("探店" in title or re.search(r"饭店|酒楼|餐厅|面馆|食堂", name)):
        poi = lookup(row, city, name, cancel, progress, fetch, cache)
        matches = poi["exact"]
        if len(matches) == 1 and not matches[0]["locationStatus"] and not poi["similar"] and catalog.checked_address(matches[0]["address"]):
            # A branch name in the directory alone does not prove the filmed branch.
            branch = re.search(r"[（(]([^()（）]*店)[）)]$", matches[0]["name"])
            if not branch or branch[1] in name:
                found.append((matches[0], identity))
        if not found and (len(matches) > 1 or matches and poi["similar"]):
            row["status"] = "conflict"
    if phase == "clues":
        network.ensure_login()
        progress("读取视频简介与分P", title or bv)
        if not row.get("metadata"):
            row["metadata"] = get_metadata(network, row)
        if not row.get("clueProgress") == "complete":
            try:
                augment_comments(network, row, cancel, progress)
            except BilibiliPaused as error:
                row.setdefault("comments", {})["error"] = str(error)
                raise
            except (bili.BilibiliError, ValueError) as error:
                row.setdefault("comments", {})["error"] = str(error)
            else:
                row["comments"].pop("error", None)
        row["clues"] = [*clue_lines(row), *local_clues(root, row)]
    if phase == "clues" or phase == "map-recheck" and row.get("metadata"):
        for clue_city, clue_name, proof, kind in find_from_text(row, city, catalog.regions(root))[:8]:
            if not clue_city or clue_city in catalog.OVERSEAS:
                continue
            poi = lookup(row, clue_city, clue_name, cancel, progress, fetch, cache)
            if len(poi["exact"]) != 1 or poi["similar"]:
                continue
            if kind == "comment" and not title_corroborates_comment(row, clue_name):
                continue
            match = poi["exact"][0]
            if not match["locationStatus"] and catalog.checked_address(match["address"]):
                branch = re.search(r"[（(]([^()（）]*店)[）)]$", match["name"])
                if not branch or branch[1] in clue_name or branch[1] in proof["excerpt"]:
                    found.append((match, proof))
        if phase == "clues" and not found and (multi or not name_ok or row["status"] == "conflict") and not row.get("addressSubtitle"):
            progress("核对开头与结尾字幕", title)
            try:
                row["addressSubtitle"] = subtitle_address_clues(network, row)
            except BilibiliPaused:
                raise
            except (bili.BilibiliError, ValueError, OSError, AttributeError, TypeError, HTTPException):
                row["addressSubtitle"] = {"status": "unavailable", "rows": []}
            row["clues"].extend(row.get("addressSubtitle", {}).get("rows", []))
        if phase == "clues" and not row.get("comments", {}).get("error"):
            row["clueProgress"] = "complete"
    for fields, proof in found:
        places(fields, {"id": bv, "identity": proof}, row)
    if found:
        row["reason"] = "视频线索、具体门店和商户地址一致"
    elif row["status"] == "conflict":
        row["reason"] = "地图有多个同名或相似地址，待确认视频里的分店"
    elif multi:
        row.update(status="multi", reason="逐家拆分，需视频内店招、地址或明确的分P证据")
    elif phase == "clues" or phase == "map-recheck" and row.get("clueProgress") == "complete":
        comments = row.get("comments") or {}
        if comments.get("error"):
            row.update(status="failed", reason="评论读取失败：" + comments["error"])
        else:
            row.update(status="pending", reason="已查简介、分P和可用评论，需复看店招、字幕或查证具体地址")
    elif row.get("mapLookupDeferred"):
        row.update(status="pending", reason="地图来源暂不可用，保留待查")
    elif not name_ok or not city_ok:
        row.update(status="pending", reason="标题未同时指明城市和具体门店，优先查简介与评论")
    else:
        row.update(status="pending", reason="地址来源未给出可与视频唯一对应的门店")
    row["checkedAt"] = timestamp()


def execute(root, action, write, backup, lock, progress, cancel):
    doc = catalog.load_videos(root)
    catalog.merge_local(root, doc)
    for row in doc["videos"].values():
        catalog.save_video_evidence(root, row, write)
    stores = catalog.load_stores(root)
    network = Bilibili(cancel)
    counters = Counter()
    provider = doc.get("addressProvider") or {}
    map_block = None
    if action != "addresses" and provider.get("status") == "blocked":
        try:
            checked = datetime.fromisoformat(provider.get("checkedAt", ""))
            if (datetime.now(timezone.utc) - checked).total_seconds() < 1800:
                map_block = provider.get("message")
        except (ValueError, TypeError):
            pass

    def fetch_maps(query, event):
        nonlocal map_block
        if map_block:
            raise AddressProviderBlocked(map_block)
        try:
            result = fetch_pois(query, event)
        except AddressProviderBlocked as error:
            map_block = str(error)
            doc["addressProvider"] = {"status": "blocked", "message": map_block, "checkedAt": timestamp()}
            raise
        if doc.get("addressProvider", {}).get("status") != "available":
            doc["addressProvider"] = {"status": "available", "message": "", "checkedAt": timestamp()}
        return result

    def save():
        with lock:
            write(root / catalog.VIDEO_FILE, doc)

    def place(fields, link, row):
        record = catalog.validate_store(dict(fields, videos=[link]), doc["videos"])
        with lock:
            official = catalog.original_stores(root)
            current = catalog.load_stores(root)
            placed, _, published = catalog.placement_index(official, current["restaurants"].values())
            if link["id"] in placed or link["id"] in published or link["id"] in catalog.withdrawn_ids(root):
                return
            original = next((r for r in official if catalog.same_formal_branch(r, record)), None)
            if original:
                row.update(existingStoreId=original["id"], status="existing")
                return
            if any(catalog.norm(record["name"]) == catalog.norm(r["name"])
                   and catalog.norm(record["city"]) == catalog.norm(r.get("city", "")) for r in official):
                row.update(status="conflict", reason="同城正式门店同名，需确认是否同店或迁址")
                return
            existing = next((r for r in current["restaurants"].values() if catalog.same_store(r, record)), None)
            if existing and (existing["status"] == "withdrawn" or any(v["id"] == link["id"] for v in existing["videos"])):
                return
            same_name = any(catalog.norm(r["name"]) == catalog.norm(record["name"]) and r["city"] == record["city"]
                            for r in current["restaurants"].values())
            if not existing and same_name:
                row.update(status="conflict", reason="同城同名地址不同，需查分店或迁址")
                return
            if existing:
                key = existing["id"]
                record = dict(existing, videos=[*existing["videos"], link], version=existing["version"] + 1)
            else:
                key = uuid4().hex
                record.update(id=key, version=1, status="located", history=[])
            record["updatedAt"] = timestamp()
            if not counters["storeWrites"]:
                backup(root / catalog.STORE_FILE)
            current["restaurants"][key] = record
            write(root / catalog.STORE_FILE, current)
            stores["restaurants"] = current["restaurants"]
            counters["storeWrites"] += 1

    save()
    if action in {"pilot", "inventory", "refresh", "all"}:
        try:
            inventory(root, doc, network, save, progress, cancel, refresh=action == "refresh")
        except (BilibiliPaused, bili.BilibiliError, ValueError) as error:
            if action != "all":
                raise
            counters["inventoryError"] = str(error)
    if action in {"inventory", "refresh"}:
        return dict(counters, **catalog.snapshot(root)["counts"])
    rows = doc["videos"]
    order = sorted(rows, key=lambda bv: (rows[bv].get("publishedAt", 0), bv), reverse=True)
    if action == "pilot":
        order = [bv for bv in PILOT if bv in rows]
    for phase in ("title", "clues"):
        if (action == "addresses" or counters["inventoryError"]) and phase == "clues":
            break
        original_videos, linked, published = catalog.placement_index(
            catalog.original_stores(root), catalog.load_stores(root)["restaurants"].values())
        def due(bv):
            row = rows[bv]
            if phase not in row.get("finishedPhases", []):
                return True
            if action != "addresses":
                return False
            if row.get("mapLookupDeferred"):
                return True
            detail = catalog.get_video(root, bv, row)
            return any(not (result.get("exact") or result.get("similar"))
                       for result in detail.get("lookups", {}).values())

        targets = [rows[bv] for bv in order if bv not in original_videos and bv not in published and not rows[bv].get("existingStoreId") and
                   rows[bv].get("status") not in {"existing", "excluded", "unavailable"} and
                   (bv not in linked or rows[bv].get("multiUnresolved")) and
                   due(bv)]
        for offset in range(0, len(targets), 10):
            for position, summary in enumerate(targets[offset:offset + 10], offset + 1):
                row = catalog.get_video(root, summary["id"], summary)
                doc["videos"][row["id"]] = row
                progress("处理地址", f"{row['title']} · {offset//10 + 1} 批",
                         current={"id": row["id"], "title": row["title"]},
                         phase=phase, phaseDone=position - 1, phaseTotal=len(targets))
                try:
                    mode = "map-recheck" if action == "addresses" else phase
                    process_video(root, row, network, cancel, progress, place, fetch_maps, mode)
                except BilibiliPaused as error:
                    row.update(status="failed", reason=str(error), checkedAt=timestamp())
                    save()
                    raise
                except (bili.BilibiliError, ValueError, KeyError) as error:
                    unavailable = error_code(error) in UNAVAILABLE
                    row.update(status="unavailable" if unavailable else "failed", reason=str(error)[:400], checkedAt=timestamp())
                else:
                    if row["status"] != "failed" and not (phase == "title" and row.get("mapLookupDeferred")):
                        phases = row.setdefault("finishedPhases", [])
                        if phase not in phases:
                            phases.append(phase)
                finally:
                    catalog.save_video_evidence(root, row, write)
                    save()
                counters[phase] += 1
                if action == "addresses" and map_block:
                    raise AddressProviderBlocked(map_block)
    if counters["inventoryError"]:
        raise BilibiliPaused(counters["inventoryError"])
    return dict(counters, **catalog.snapshot(root)["counts"])

