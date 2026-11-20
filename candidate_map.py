"""把视频自动分析结果整理为“待核验地图候选”。

候选点使用城市中心作为临时展示位置，并明确写入 approximateLocation=True；
它们不是已核验门店，也不会写入 restaurants.json。这样用户能先看到真实视频
中识别出的店名、菜品、价格和截图，再补充门牌坐标后正式入图。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

try:
    from video_analyzer import dish_name_is_plausible
except ImportError:  # static data generation can still run from a copied script
    def dish_name_is_plausible(name: str, line: str = "", source: str = "speech") -> bool:
        return 2 <= len(str(name or "").strip()) <= 12


CITY_COORDINATES = {
    "济宁": (35.4149, 116.5875), "许昌": (34.0357, 113.8523), "北京": (39.9042, 116.4074),
    "三亚": (18.2528, 109.5120), "玉林": (22.6364, 110.1648), "曼谷": (13.7563, 100.5018),
    "湛江": (21.2707, 110.3594), "香港": (22.3193, 114.1694), "沈阳": (41.8057, 123.4315),
    "晋城": (35.4907, 112.8513), "新乡": (35.3030, 113.9268), "漳州": (24.5130, 117.6470),
    "毕节": (27.3017, 105.2863), "泰州": (32.4550, 119.9230), "清远": (23.6820, 113.0560),
    "博白": (22.2730, 109.9800), "海口": (20.0440, 110.1999), "广州": (23.1291, 113.2644),
    "上海": (31.2304, 121.4737), "天津": (39.3434, 117.3616), "顺德": (22.8407, 113.2939),
    "赤峰": (42.2683, 118.9568), "首尔": (37.5665, 126.9780), "釜山": (35.1796, 129.0756),
}

STORE_NOISE = re.compile(r"学校|市场|街边|居民楼|路边|某种|有两层|几层|一眼|清真餐厅$|偷点|绝对算不上|感觉这么|又能楼|从宝货|真的就在|有机会有|待核对")
STORE_PHRASE_NOISE = re.compile(r"^(?:在|还不如|怎么|但是|因为|去|这|她的|广西|湛江|海南|深圳|新华医院|不接|有|又不是|其实|给顾客|严格|看着|比较|跟|牡丹楼可是|去面馆|第二|还是|找了|就分|那个|没有|不如|真不知道|吃过一次|绝对|感觉|又能|从宝货)")
STORE_SUFFIX = re.compile(r"餐馆|餐厅|饭店|酒家|酒楼|饭庄|面馆|粉店|食府|大排档|烧烤店|包子铺|小吃街|老字号|公司|大厦|山庄|轩|楼|馆|坊|居|堂|阁")
LOCATION_SUFFIX = re.compile(r"(?:路|街|巷|大道|胡同|市场|商场|小吃街|宾馆|医院|家园|路口|校区|高中|中学|大学|农贸市场)$")
LOCATION_EXTRA_NOISE = re.compile(r"真的就在街|就在街$|有机会有牛鱼|从宝货|待核对")
DISHEVIDENCE_NOISE = re.compile(r"有机会有|外皮酥|油再尝尝|澳洲澳洲牛奶|变红肉鱼|剪了一个粉|共和三博粉|买蛋包|杂油粉|蒸饼鱼")
COMMENT_DISH_ALLOWLIST = {
    "仔姜皮蛋", "烟熏黑脚鸭", "蒜蓉粉丝扇贝", "上汤时蔬", "帝皇炒饭", "锅气粉", "炸猪皮", "猪尾巴",
    "鸽吞翅", "仙鹤神针", "豉油鸡", "太爷鸡", "马拉糕", "玉米发糕", "芽菜炒饭", "牛瘪饭",
    "黑胡椒炒饭", "花石羊肉汤", "酸辣牛肉粉", "杂炣",
    "炒蛋", "牛油多士", "多士", "炖鸡蛋", "菠萝包", "秧草包", "五丁包", "腰头包", "蒜蓉粉丝", "清远鸡",
    "红烧澳洲和牛面肉", "蟛蜞膏", "碗仔翅",
    "罗氏虾", "生料粉", "护心肉", "水蒸鸡", "猪杂", "隔山肉", "鸡饭", "海南鸡饭", "鲜肉包",
}
LOCATION_NOISE = re.compile(r"我|你|他|她|这|那|然后|很多|味道|口感|地方|应该|可以|不能|附近|怎么|哪个|一个|还得是|干饭|因为|而且|只是|有些|大都|不信|基本|早上|现在|据说|古代|行刑|想吃|好吃|市场买|市场价|菜市场|海鲜市场|理发|路边|街边|不如|不一定|别骂|看顶|弯路|公路|马路|脑回路|跑路|过马路|上路|^大街$|以前|感觉|本地|减肥|印度|欧美|日常|老唐|猪猪|鸡子|味分子|英国|蓝蓝|开往|大连|放到|随便|主要|没钱|可能|赏未来|痛失|网红|著名|荒野|猜|害得|全是|行人|高平|还不算|大一点|在日本|退屋里|退屋里市场|买家|泰州路$|库尔勒|北京农贸市场|其实|其實|华人路|热河路|以前街|解题思路|路过|过年|学校门口|网红市场|著名|高速路|春节|回家路|交警|改装电摩")
KNOWN_STORE_NAMES = {
    "利民餐馆", "小辫子", "诚义酒家", "芳袭人", "田野", "瑞元亭", "云海甏肉", "马驿桥",
    "老寇记", "红星家园", "竹竿巷", "运河城", "马村煎包", "济宁烤鱼博物馆",
}


def _slug(value: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(value or "")).strip("-")[:48] or "candidate"


def _dish_ok(item: dict) -> bool:
    name = str(item.get("name") or "").strip()
    if len(name) < 2 or len(name) > 12:
        return False
    evidence = " ".join(str(value) for value in (item.get("evidence") or []))
    if not dish_name_is_plausible(name, evidence, str(item.get("confidence") or "speech")):
        return False
    if DISHEVIDENCE_NOISE.search(name):
        return False
    if item.get("selected") is False:
        # Exact menu names in public danmaku are useful evidence even when the
        # comment does not contain a verb such as “点了”. Keep only a curated
        # food dictionary and mark these cards as evidence-only in the output.
        confidence = str(item.get("confidence") or "")
        score = float(item.get("score", 0) or 0)
        speech_count = int(item.get("speechCount", 0) or 0)
        comment_count = int(item.get("commentCount", 0) or 0)
        negative_count = int(item.get("negativeEvidenceCount", 0) or 0)
        is_speech_evidence = confidence == "speech" and speech_count > 0 and score >= 0.34 and negative_count == 0
        is_comment_evidence = (
            confidence == "comment"
            and name in COMMENT_DISH_ALLOWLIST
            and score >= 0.30
            and negative_count <= 2
            and (
                comment_count >= 2
                or int(item.get("orderEvidenceCount", 0) or 0) > 0
                or item.get("price") is not None
            )
        )
        if not (is_speech_evidence or is_comment_evidence):
            return False
        item["evidenceOnly"] = True
    if str(item.get("confidence") or "") == "comment" and int(item.get("speechCount", 0) or 0) == 0 and name not in COMMENT_DISH_ALLOWLIST:
        return False
    if str(item.get("confidence") or "") == "comment" and int(item.get("speechCount", 0) or 0) == 0:
        # A comment can describe another restaurant, make a recommendation,
        # or ask a question. Such lines are not evidence that this video ate
        # the dish, even when “点个/吃吃” makes the generic scorer positive.
        if re.search(r"不能|有吗|想起来|推荐|一定要|去吃|去大班楼|去尝尝|刚吃|依旧|不如|以前", evidence):
            return False
    # 质量字段是 v20 才有；旧结果仍保留前几条作兼容展示。
    score = float(item.get("score", 0.5) or 0.5)
    if score < 0.30:
        return False
    if str(item.get("confidence") or "") == "comment" and int(item.get("speechCount", 0) or 0) == 0 and name not in COMMENT_DISH_ALLOWLIST and int(item.get("orderEvidenceCount", 0) or 0) <= 0 and item.get("price") is None:
        return False
    # 泛类别只有在视频中出现点菜/价格证据时才进入地图，而不是把评论比较
    # 里的“火锅、炒饭、烧烤”当成实际点单。
    categories = {"火锅", "烧烤", "烤串", "烤鱼", "凉菜", "炒饭", "炒面", "拉面", "牛肉", "鸭肉", "海带", "豆皮", "排骨", "鸡汤", "油条", "豆浆", "豆汁（豆浆）", "包子", "鸡饭", "烧鸡", "蒸鸡", "羊肉串", "馄饨", "牛杂", "猪杂", "炒鸡"}
    if name in categories and not (item.get("price") is not None or int(item.get("orderEvidenceCount", 0) or 0) > 0):
        return False
    return True


def _store_ok(item: dict) -> bool:
    name = str(item.get("name") or "").strip()
    if len(name) < 2 or len(name) > 18 or STORE_NOISE.search(name) or STORE_PHRASE_NOISE.search(name):
        return False
    confidence = str(item.get("confidence") or "")
    quality = float(item.get("quality", 0.0) or 0.0)
    return confidence == "title" or name in KNOWN_STORE_NAMES or bool(item.get("explicitName")) or (quality >= 0.65 and STORE_SUFFIX.search(name) and len(name) <= 12)


def _location_ok(value: str) -> bool:
    value = str(value or "").strip(" ，。！？:：")
    return 3 <= len(value) <= 18 and bool(LOCATION_SUFFIX.search(value)) and not LOCATION_NOISE.search(value) and not LOCATION_EXTRA_NOISE.search(value)


def _review(result: dict) -> str:
    reviews = result.get("reviewCandidates") or []
    def usable(item: dict) -> bool:
        text = str(item.get("text") or "").strip()
        han = len(re.findall(r"[\u4e00-\u9fff]", text))
        if han < 8:
            return False
        # Whisper 低质量片段常把地名、人名和价格串成不可读长句；这些
        # 不应直接作为整体评价展示。
        if len(text) > 180 and han / max(1, len(text)) < 0.45:
            return False
        if re.search(r"真假书子|到战家|没忙的|能够提问|鞋带评论|猪兰|大厂吃|我到厂|冬景辣|冲进去大厂", text):
            return False
        return True
    speech = [item for item in reviews if item.get("time") is not None and usable(item)]
    fallback = [item for item in reviews if usable(item)]
    selected = (speech or fallback)[:3]
    if selected:
        return "；".join(str(item.get("text") or "").strip() for item in selected if item.get("text"))
    return "视频自动分析候选：评价需按视频原文核对。"


def _materialize_image(root: Path, value: str, video_id: str, index: int) -> str:
    if not isinstance(value, str) or not value or re.match(r"^(?:https?:|data:|/)", value, re.I):
        return value or ""
    normalized = value.replace("%5C", "/").replace("\\", "/")
    source = (root / normalized.lstrip("/")).resolve()
    if not source.is_file() or not str(source).startswith(str(root)):
        return value
    safe_video = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id or "video")) or "video"
    target_dir = root / "assets" / "images" / "analysis" / safe_video
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"candidate-{index:02d}{source.suffix.lower() or '.jpg'}"
    # 候选筛选规则可能把粗粒度关键帧替换成时间点精确截图；每次生成时
    # 都同步覆盖目标，避免静态包残留旧图片。
    # 当开发服务器/图片查看器正在使用目标文件时，Windows 可能拒绝覆盖。
    # 若源文件就是目标文件则无需复制；若旧目标被占用则保留旧的可用副本，
    # 不能因为一个锁定的缩略图让整批候选数据生成失败。
    if source.resolve() != target.resolve():
        try:
            shutil.copy2(source, target)
        except PermissionError:
            if not target.is_file():
                return value
    return f"assets/images/analysis/{safe_video}/{target.name}"


def build_candidates(results_dir: Path) -> tuple[list[dict], dict]:
    restaurants: list[dict] = []
    index: dict = {}
    for path in sorted(results_dir.glob("*.json")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        video = result.get("video") or {}
        fields = result.get("fields") or {}
        city = str(fields.get("city") or "").strip()
        if city not in CITY_COORDINATES:
            continue
        province = str(fields.get("province") or "").strip()
        lat, lon = CITY_COORDINATES[city]
        raw_dishes = [dict(item) for item in result.get("dishCandidates", [])]
        dishes = [item for item in raw_dishes if _dish_ok(item)]
        for item in dishes:
            # 弹幕中的“我是七块/一百块”常是评论者自己的消费；如果没有
            # 同名语音证据，只保留菜名，不把该数字写成单品价。
            if (
                str(item.get("confidence") or "") == "comment"
                and int(item.get("speechCount", 0) or 0) == 0
                and item.get("price") is not None
                and str(item.get("name") or "") not in str(item.get("priceEvidence") or "")
            ):
                item["price"] = None
                item["priceEvidence"] = ""
        dishes.sort(key=lambda item: (item.get("selected") is not False, float(item.get("score", 0) or 0)), reverse=True)
        dish_evidence_only = any(item.get("evidenceOnly") for item in dishes)
        if not dishes and raw_dishes:
            # 没有足够证据时宁可显示“待核对”，也不把弹幕泛泛提到的菜
            # 伪装成博主点过的菜。高分语音候选仍可作为证据-only 入口。
            evidence_only = [
                item for item in raw_dishes
                if str(item.get("confidence") or "") == "speech"
                and float(item.get("score", 0) or 0) >= 0.58
                and item.get("selected") is not False
                and dish_name_is_plausible(str(item.get("name") or ""), " ".join(str(v) for v in (item.get("evidence") or [])), "speech")
            ]
            if evidence_only:
                dishes = sorted(evidence_only, key=lambda item: float(item.get("score", 0) or 0), reverse=True)[:6]
                dish_evidence_only = True
        dishes = dishes[:18]
        for dish_index, dish in enumerate(dishes, start=1):
            dish["image"] = _materialize_image(results_dir.parent, dish.get("image", ""), video.get("id") or path.stem, dish_index)
        stores = [item for item in result.get("storeCandidates", []) if _store_ok(item)]
        seen = set()
        stores = [item for item in stores if not (item.get("name") in seen or seen.add(item.get("name")))]
        # 非合集视频标题中的店名优先；合集只保留识别出的真实候选名称。
        for store in stores[:12]:
            name = str(store.get("name") or "").strip()
            if not name:
                continue
            evidence = store.get("evidence") or []
            location_candidates = result.get("locationCandidates") or []
            store_time = store.get("sourceTime")
            nearby_locations = location_candidates
            if store_time is not None:
                timed = [item for item in location_candidates if item.get("sourceTime") is not None]
                radius = 35 if str(store.get("source") or "") == "comment" else 120
                nearby = [item for item in timed if abs(float(item.get("sourceTime")) - float(store_time)) <= radius]
                if nearby:
                    nearby_locations = nearby
                elif str(store.get("source") or "") == "comment":
                    nearby_locations = []
            elif str(store.get("source") or "") == "title":
                # 标题店名只能绑定语音中明确说出的地点；不要把评论区
                # 推荐的道路自动套到店铺地址上。
                spoken_locations = [item for item in location_candidates if item.get("source") == "speech" and float(item.get("quality", 0) or 0) >= 0.65]
                nearby_locations = spoken_locations or []
            if store.get("explicitName"):
                evidence_text = " ".join(str(value) for value in evidence)
                explicit_locations = [item for item in location_candidates if str(item.get("name") or "") in evidence_text]
                if explicit_locations:
                    nearby_locations = explicit_locations
            address_candidates = [item.get("name") for item in nearby_locations if _location_ok(item.get("name", ""))]
            # 合集/多店视频按出现时间切分菜品，避免每个候选店都显示整条视频的菜单。
            store_dishes = dishes
            if store_time is not None:
                timed_dishes = [item for item in dishes if item.get("sourceTime") is not None]
                nearby_dishes = [item for item in timed_dishes if abs(float(item.get("sourceTime")) - float(store_time)) <= 110]
                if nearby_dishes:
                    store_dishes = nearby_dishes
                elif str(store.get("source") or store.get("confidence") or "") == "comment":
                    # 评论区只提到的店没有可靠的博主点菜时间；不把其他店的菜复制过来。
                    store_dishes = []
            if str(store.get("source") or "") == "comment":
                # 弹幕推荐的店只作为“视频提及候选”展示，不能把博主语音中的菜
                # 自动归给它；用户可在本地确认后正式入图。
                store_dishes = []
            # 菜品图片/证据只为该店保留，详情面板可明确显示“未找到同时间点菜”。
            store_dishes = [dict(item) for item in store_dishes[:18]]
            for dish_index, dish in enumerate(store_dishes, start=1):
                dish["image"] = _materialize_image(results_dir.parent, dish.get("image", ""), video.get("id") or path.stem, dish_index)
            address = (
                f"{province}{city}{address_candidates[0]}（视频提到的地标，门牌待核验）"
                if address_candidates
                else f"{province}{city}（城市级候选，具体门店地址待核验）"
            )
            restaurants.append({
                "id": f"candidate-{video.get('id', path.stem)}-{_slug(name)}",
                "status": "candidate",
                "approximateLocation": True,
                "locationSource": "视频城市字段；尚未核验门牌坐标",
                "name": name,
                "province": province,
                "city": city,
                "address": address,
                "addressCandidates": address_candidates[:8],
                "longitude": lon,
                "latitude": lat,
                "coverImage": video.get("cover") or "",
                "cuisine": "待识别",
                "averagePrice": fields.get("averagePrice") if fields.get("averagePrice") is not None else 0,
                "rating": 0,
                "review": _review(result),
                "videoUrl": video.get("url") or "",
                "dishes": store_dishes,
                "dishEvidenceOnly": dish_evidence_only or not bool(store_dishes) or any(
                    str(item.get("confidence") or "") == "comment" and int(item.get("speechCount", 0) or 0) == 0
                    for item in store_dishes
                ),
                "evidence": evidence[:4],
                "storeConfidence": store.get("confidence", "candidate"),
                "sourceVideoId": video.get("id") or path.stem,
            })
        index[video.get("id") or path.stem] = {
            "title": video.get("title") or "",
            "dishes": len(dishes),
            "stores": len(stores),
            "locations": len(result.get("locationCandidates") or []),
            "status": result.get("transcript", {}).get("status", "unknown"),
            "updatedAt": result.get("analysisVersion", ""),
        }
    # 同一视频的重复候选去重，保留第一条证据。
    unique = {}
    for item in restaurants:
        unique.setdefault(item["id"], item)
    return list(unique.values()), index


def write_candidate_files(root: Path) -> dict:
    restaurants, index = build_candidates(root / "analysis-results")
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "candidate-restaurants.json").write_text(json.dumps(restaurants, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (data_dir / "analysis-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"candidates": len(restaurants), "videos": len(index), "updatedAt": datetime.now(timezone.utc).isoformat()}


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    print(json.dumps(write_candidate_files(root), ensure_ascii=False))
