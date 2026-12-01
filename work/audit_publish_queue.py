"""只读审计：把 pickedDishes 拆成「可直接确认 / 只需看图 / 缺要素」三档，排成发布队列。

用途：地图上 0 家来自新工作流（§2），要往前走只能逐店确认。这个脚本不写任何数据，
只回答一个问题：**先看哪几家、每家哪几条最省事**。

分档规则（全部来自 pickedDishes 自身字段，不猜）：
  P  published  这道菜已经在 data/restaurants.json 里（按去括号后的菜名比对）→ 不用再看
  A  anchored   图是「字幕点名」那一帧（画面上写着这道菜）+ 有价 + 有博主原话 → 打开就能勾
  B  candidate  图来自候选帧／已审计帧（suggested / audit-reviewed）+ 有价 + 有原话 → 扫一眼图
  C  partial    有图有依据，但没有价 → 要人补价，不能直接发（缺原话不算，描述留空即可）
  D  weak-image 图是吃播时段自动截的（eat-window），或根本没有图 → 先解决「这是哪道菜」
  X  rejected   人工看过并否决（REJECTED 表里有理由）→ 不再推荐，也不该每周重新冒出来

P 档是 2026-11-03 第一轮发布后补的：A 档 21 条里有 4 条（阿狗烧麦 拌面/拌鸭血、
郝大妈 仔姜肉丝、福籍菜 炒草芽）其实早就在地图上，不比对就会重复推荐已做完的活。

`publishNeedsReview` 不参与分档：它表示「图是机器挑的，请人看一眼」，B/C/D 都存在，
分档回答的是「这张图有没有依据」，两件事不能混。图状态取
`imageSelection.status`（`dish_shot.attach` 写入），缺省回落 `shot.status`。

用法：
  python work/audit_publish_queue.py            # 打印汇总
  python work/audit_publish_queue.py --json     # 打印每家店的明细队列
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULT_DIR = ROOT / "analysis-results"
REPORT = ROOT / "data" / "dish-backfill-report.json"
RESTAURANTS = ROOT / "data" / "restaurants.json"
QUEUE_OUT = ROOT / "work" / "publish-queue-20261103.json"


STRONG_STATUS = {"caption-anchored"}
CANDIDATE_STATUS = {"suggested", "audit-reviewed-needs-user-confirmation"}

# 「（小份）」「(半只)」「（4只）」这类规格后缀不属于菜名，比对时去掉。
PAREN = re.compile(r"[（(][^）)]*[）)]")
# 跨层重名：派生层常把做法写在前面（咸蛋黄焗番茄 vs 蛋黄焗番茄）。
MODIFIER_PREFIX = ("咸", "甜", "香", "鲜", "老", "秘制", "招牌")
# 派生层按 ASR 听错、发布时按烧录字幕改名的：派生名 → 实发名。
# 不登记的话，队列会把已经发过的那条一直当 B 档推荐，第二次点就可能重发。
NAME_FIXES = {
    "BV1ax4y1b7ZT": {"炸酥肉": "炸醋肉"},  # 字幕写的是「炸醋肉15块」
    # 2026-11-06 §9ab：B 档扫尾时发现的同菜异写，都不是新菜，登记后可归 P。
    "BV1H4LD6QEgb": {"美式三明治": "牛肉三明治"},      # 同一份牛排三明治，都是 124
    "BV1fEsizVEKS": {"当红炸子鸡": "炸子鸡"},          # 炸子鸡＝当红炸子鸡，都 380/半只
    "BV1jSfdBYEJN": {"烧和牛脸肉": "红烧澳洲和牛面肉"},  # 旧行证据自带两个叫法，同为 540
    "BV1j8YxzeEh6": {"手工海蛎酥": "海鲜酥"},          # 旧行证据写的是「手工海鲜酥68块」
    "BV1hU4y1g7sp": {"皇家佛跳墙": "官家佛跳墙"},      # 同一帧字幕两种读法，都 398
    "BV1mg4y1x7n9": {"香椿豆瓣": "香椿川豆瓣"},        # 同一道菜，都 198
    "BV1remqYwEPn": {"花面": "桃花面"},                # 96.85s 漏了「桃」字，两秒后同一碗写全 12 元
    # 2026-11-06 §9ac：发布时把 OCR 错字改成了正字，队列比的是派生名，得登记才不会重复推。
    "BV1YT2TB9EY5": {"老奶洋芋炒筒蒿": "老奶洋芋炒茼蒿"},   # 「筒蒿」是「茼蒿」的 OCR 错字
    "BV1K4D5YJEaG": {"香煎鹅肝配糖心蛋": "香煎鹅肝配溏心蛋"},  # 「糖心蛋」是「溏心蛋」的错字
    "BV1T34y1X7Ae": {"小龙虾是就（小份）": "小龙虾"},        # 「是就」是 ASR 多出来的字，实发名取「小龙虾」
    # 2026-11-06 §9ad：帧上烧录字幕是「蛏爆蛋35块」，OCR 把「蛏」读成「撑」。
    "BV1vJ4m1G7C3": {"撑爆蛋": "蛏爆蛋"},
    # 2026-11-06 §9ag：D 档剩的 5 条里有两条其实早就发过了，只是派生名与发布名不同。
    # 不登记的话它们会一直当 D 档推，而 D 档的定义是「图没依据」，会让人以为要去补图。
    "BV1nv5Z6vEgw": {"凉庭水蒸鸡": "水蒸鸡"},          # 同一道菜：85s 那帧就是凉庭水蒸鸡的特写，地图上叫「水蒸鸡」
    "BV1oS421w7b4": {"过去王府秘制鸡（半只）": "秘制鸡（半只）"},  # 「过去王府」是 ASR 衍字，同一帧字幕「秘制鸡半只36」
}

# 「可补价 / 价格冲突」两个提示的已知误报：条目本身已发布且发布正确，只是派生层的价格
# 与已发布口径不同，或派生层的价格根本没有画面依据。登记后不再在汇总里提示，避免每次
# 跑审计都被这两条干扰。注意与 REJECTED 的区别：REJECTED 是「不发布」，这里是「已发布、别动」。
PRICE_NOTE_IGNORED = {
    # 2026-11-07：派生层 138 元，但唯一候选帧是 eat-window-proposal（吃播时段自动截帧），
    # 画面只有博主举杯说话、没有菜单/价签/字幕报价，138 无画面依据。已发布的 not_mentioned 是对的。
    ("BV12NZZB7EAM", "炒鸡"): "派生层 138 元无画面依据（吃播自动帧，无菜单/价签/报价字幕）",
    # 2026-11-07：不是冲突，是两个口径。imageSelection.reason 原文：
    # 「33元/斤和实收56.1分开，所吃1.7斤来自明确口述」。33×1.7=56.1，对得上。
    ("BV1k1tHefEyf", "泡菜罗非鱼"): "33元/斤是单价、56.1元是实收（1.7斤），两个口径都对，非冲突",
}

# 人工看过并否决的：不发布、也不该每周重新推出来。理由必须写清，方便日后复核。
REJECTED = {
    # === 2026-11-08 §9ao：龙井草堂重跑分析后新增的 3 条候选 ===
    # 背景：该视频原字幕轨 auth-required，用户重新登录后重跑分析拿到中文字幕（117 条，匹配 55 处），
    # 但同时让 OCR/ASR 多抓出 3 条不该收的候选。已发布的 3 道菜（遗园蟹股 100／舍得 228／对酒当歌 328）不受影响。
    "BV1w14y1V7qh": {
        "浙江杭州龙井草堂": "店名被当成菜名（画面片头店招「浙江杭州龙井草堂」），不是菜品",
        "用到近": "ASR 碎片，不是菜名；10 元来自前后文，无法确认是某道菜的价",
        "螃蟹腿": "与已发布的「遗园蟹股」是同一道菜：同为 100 元，时间 53.5s vs 57.0s，"
                  "「遗园蟹股100一位」是菜名正名，「这个螃蟹腿100这一碗」是博主口语描述，不重复收",
    },
    "BV1K4D5YJEaG": {
        "黑珍珠虾蟹双鲜": "画面烧录字幕实为「清溜河虾仁」，菜名对不上；138 也没有独立报价帧（二次否决）",
    },
    "BV1umNJe3EtP": {
        "厚力排骨汤": "同一段里「7 块钱」也在说蒸饺，无法确认是这盅汤的价（二次否决）",
    },
    "BV1mg4y1x7n9": {
        "普洱": "茶饮不是菜品（198 一壶），地图只收吃的菜，不再推荐",
        "一壶茶": "同上一壶茶的重复条目，茶饮不算菜品",
    },
    "BV1rD4y1L7H9": {
        "奶酪芝麻菜可能会有": "菜名是 ASR 碎片（「奶酪芝麻菜可能会有」），5 元来自「这顿是 5xxx」的整餐总价，"
                            "不是单菜价；要收得先人工改名并重新定价",
    },
    # === 2026-11-06 §9ad：D 档 45 条「定菜」 ===
    # 绝大多数不是菜：OCR 把店招、碗套、菜单牌、整餐价读成了菜名。
    # 判定依据是 sourceTime 前后字幕原文 + 这家店 data/restaurants.json 里已收的菜，逐条写进理由。
    # 一、名字是店名／招牌／ASR 语气词，全片没把这道当菜点过
    "BV182Vw6dEzg": {
        "猪杂": "「猪杂」是店招也是店名（山庄猪杂）；字幕 252s 说的是整餐 57 元，不是单菜",
    },
    "BV1zLMHzcERj": {
        "好再来饭": "店名「好再来饭店」被 OCR 截断；102.5s 博主在等菜上来，全片没点这道",
    },
    "BV1T34y1X7Ae": {
        "蟹老宋打": "店名「蟹老宋」多读一个「打」（字幕「做个总结啊 蟹老宋打」），不是菜名",
    },
    "BV1Ln1yYTEFW": {
        "叶家奶": "店名「叶家」加 OCR 残字；151s 字幕在读弹幕祝福，与菜无关",
        # 2026-11-06 §9af：D 档逐帧核完，确认这条片子没拍这道菜（不是「窗口不够宽」）。
        "香芋蒸排骨": "全片没有这道菜的镜头：56.4s「好香芋蒸排骨55」是口播报的价，84.5s 那帧是豆豉蒸排骨"
                      "（字幕「吃芋头」），95s 起是红焖客家素豆腐。配不上图，不发",
    },
    "BV1a8411J74U": {
        "上海遇外滩": "店名「上海遇外滩」，来自 6.8s 的店招 OCR，不是菜",
        # 2026-11-06 §9ag：D 档最后一条，价是真的、卡的是图。
        "花生汤": "价是真的（211.24s 字幕「两碗花生汤七七十六」），但全片没有花生汤的镜头："
                  "211.2s 那帧是博主低头看账单、面前盘子已空（字幕「两碗花生汤76」），"
                  "210–240s 整段是对着账单逐道点评，175s/180s 一带是龙虾汤沁花心白、237s 起是大肠包小肠。"
                  "拉宽到 ±20s 仍只有人物/账单/别的菜，按 §1b 配不上图，不发",
    },
    "BV1hi421a7BK": {
        "烤鸡": "店名「化工厂洪桥烤鸡」的泛称；12.5s 字幕只念了「贵州遵义化工厂球场坝虹桥烤鸡 仨人340」",
        "球场坝洪桥烤鸡": "同上，整句店名被读成了菜名",
    },
    "BV1SoRSBfEX1": {
        "鸡饭嘞": "「鸡饭嘞」是 ASR 的语气词（字幕「有时候鸡饭呢」）；店名已收「海南鸡饭」，重复",
    },
    # 二、OCR 把两样东西拼成一行，或把整餐价/包间费当成单菜价
    "BV1ww4m1i7rw": {
        "牛排牛肉羹": "「牛排」和「牛肉羹」被拼成一行；牛排 19 元已收，牛肉羹全片没单独报价",
        "牛肉丸毛肚": "字幕「牛肉丸 / 毛肚也是毛肚啥呀」是两样，拼成一道两头都不对",
        "牛腰子牛肉": "字幕「牛腰子牛肉 / 蹄筋 / 另一块牛肉」是连读，实际是牛腰子和两样牛肉三段",
        # 2026-11-06 §9ag：D 档最后一条。牛杂面碗里确实有丸子，但没有独立特写，按 §1b 不发。
        "牛肉丸": "56.36s 字幕只念了「牛肉丸」三个字，画面是那碗牛杂面（63.5s 帧里丸子泡在汤中、"
                  "主体是牛肉/牛肚/牛百叶），全片没有牛肉丸的独立特写。配不上图，不发",
    },
    "BV1qW4y1q7nm": {
        "从面上看吃菜": "字幕「总店这顿呢从面上看 / 吃菜是423」——423 是整桌价，不是一道菜",
    },
    "BV1Lt4y1L72W": {
        "加一屉包子": "字幕「这五个菜在一起烧的是一百八十六」，186 是五个菜合计，包子本身没报价",
    },
    "BV1Qc41147Gg": {
        "小猪": "字幕「按包间收费有抵消 / 小猪2000 / 大桌2500」，2000 是包间最低消费，不是菜",
        "鄂州古寺牛上脑": "就是这家已收的「澳洲谷饲牛上脑 99」——ASR 把「澳洲谷饲」读成了「鄂州古寺」",
        # 2026-11-06 §9af：D 档逐帧核完，这三条菜名全在读菜单段，全片没有对应画面。
        "原产地四季菜篮子": "菜名在 92s 的点单/读菜单段，同段画面是博主本人与店堂空镜（81s/83.5s 都看过），"
                            "全片再没出现这道菜的特写。配不上图，不发",
        "潮汕手打牛肉丸": "菜名在 84–87s 读菜单段，全片没有牛肉丸的特写画面。配不上图，不发",
        "菌类拼盘": "菜名在 91–94s 读菜单段，全片没有菌类拼盘的画面。配不上图，不发",
    },
    "BV1bvTp6AEzz": {
        # 2026-11-06 §9ag：D 档最后一条。菜名未定 + 没有这只鸭的特写，两个条件都不满足。
        # ⚠️ 2026-11-11 用户用播放器截图纠正：这条否决**只针对派生层这个泛称条目**
        # （pickedDishes 里的「广西玉林福绵鸭」，srcTime=293.05），
        # **不是** 125.5s 那个真实候选。125–127s 有清晰的整盘白切鸭特写
        # （frame-000254「点的是一斤哦」/ frame-000255「41块」），
        # 该候选 `福绵鸭哈` price=41 known，已按「福绵鸭 41 元/斤」发布（§9bb）。
        # 别再拿这条否决去挡 125.5s 的候选。
        "广西玉林福绵鸭": "派生名是店名带出来的泛称：片子里鸭子是整只上桌（247.63s「弄着一斤鸭」），"
                          "博主全程在讲白切鸡/鸭的做法，没给这只鸭单独定名；画面只有 233–247s 的桌面全景"
                          "（多盘菜＋店招＋邻桌），没有福绵鸭的特写。菜名没定、图也没有，不发",
    },
    # 三、与这家店已收的菜重复（同价同物，只是名字被读歪）
    "BV1RNHDzqE7y": {
        "毒蛇面馆上海本粥": "同一行字（碗套上的「上海本帮面」）的三种 OCR 读法；这家已收「响油鳝丝拌面 44」，44 也对得上",
        "毒蛇面馆上海本锅": "同上，同一行的另一种读法",
        "蛋蛇面馆上酒本面": "同上，同一行的第三种读法",
    },
    "BV17Z421L7Yc": {
        "蹄花翅": "菜名是博主自己猜的（字幕「看他能换几个叫什么蹄花翅是吧」），同段画面是卤水鹅头；"
                 "这家已收「潮汕老鹅头 268」，398 一位没有对应这道菜的画面",
    },
    "BV13kDbYvEr9": {
        "帝王蟹": "字幕「然后帝王蟹190 / 那我来一个板蟹吧」——博主看过报价改点了板蟹，帝王蟹没点",
        "银贝": "海鲜池上方菜单牌的 OCR；这桌点的是扇贝（95 一斤、三个共 187.15），20 元对不上，店里已收「扇贝 95/斤」",
    },
    "BV1Nx3uz2Edj": {
        "原榨果汁": "8-9s 的店招/界面 OCR，是饮品；且与下一条同价 15.9，是同一行的两种读法",
        "喝奶茶": "同上，「喝奶茶」是 OCR 残句，不是菜名，饮品也不收",
    },
    # 注意：REJECTED 是「videoId → {菜名: 理由}」，同一个 videoId 只能出现一次。
    # 2026-11-06 §9af 就踩过：新加的条目在文件末尾又写了一遍 "BV1Ln1yYTEFW" / "BV1Qc41147Gg"，
    # Python 字典后写的覆盖前面的，把 §9ad 已经登记的「叶家奶」「小猪」「鄂州古寺牛上脑」整组冲掉了，
    # 队列里那三条重新变回 D 档。加条目**必须并进上面已有的那一段**，不要另起一段。
}


def base_name(name: str) -> str:
    return PAREN.sub("", name or "").strip()


def name_variants(name: str) -> list[str]:
    """比对用的候选名：本身 + 去掉一个修饰前缀，长的排前面。"""
    base = base_name(name)
    out = [base]
    for prefix in MODIFIER_PREFIX:
        if base.startswith(prefix) and len(base) > len(prefix) + 1:
            out.append(base[len(prefix):])
    return [item for item in out if item]


def image_status(row: dict) -> str:
    selection = row.get("imageSelection") or {}
    return selection.get("status") or (row.get("shot") or {}).get("status") or ""


def published_index(restaurants: list[dict]) -> dict[str, list[dict]]:
    """sourceVideoId → 已发布菜品（只留比对需要的字段）。"""
    index: dict[str, list[dict]] = {}
    for store in restaurants:
        video_id = store.get("sourceVideoId")
        if not video_id or not store.get("dishes"):
            continue
        index[video_id] = [
            {
                "name": dish.get("name") or "",
                "base": base_name(dish.get("name") or ""),
                "price": dish.get("price"),
                "image": dish.get("image") or "",
            }
            for dish in store["dishes"]
        ]
    return index


def match_published(row: dict, existing: list[dict]) -> dict | None:
    """返回命中的已发布行，附带命中方式：exact（同名）或 fuzzy（只差修饰前缀）。"""
    for variant in name_variants(row.get("name") or ""):
        for dish in existing:
            if dish["base"] == variant:
                exact = variant == base_name(row.get("name") or "")
                return {**dish, "matchedAs": variant, "match": "exact" if exact else "fuzzy"}
    return None


def classify(row: dict, existing: list[dict] | None = None) -> str:
    if existing and match_published(row, existing):
        return "P"
    if not (row.get("image") or ""):
        return "D"
    has_price = row.get("price") is not None
    status = image_status(row)
    # 「有没有原话」只决定 description 写不写，不决定能不能发：
    # 没有干净原话时描述留空即可（§9ab 起 20 多道都是这么发的）。
    if has_price and status in STRONG_STATUS:
        return "A"
    if has_price and status in CANDIDATE_STATUS:
        return "B"
    if status in CANDIDATE_STATUS or status in STRONG_STATUS:
        return "C"
    return "D"


def build() -> dict:
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    published = published_index(json.loads(RESTAURANTS.read_text(encoding="utf-8")))
    stores = []
    totals = {"P": 0, "A": 0, "B": 0, "C": 0, "D": 0, "X": 0}
    for store in report.get("restaurants") or []:
        video_id = store.get("id")
        picked = store.get("picked") or {}
        if not picked.get("count"):
            continue
        path = RESULT_DIR / f"{video_id}.json"
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        existing = published.get(video_id) or []
        rows = []
        for row in data.get("pickedDishes") or []:
            # 比对用改过名的副本，输出仍保留派生层的原名（可追溯）。
            fixes = NAME_FIXES.get(video_id) or {}
            match_row = {**row, "name": fixes.get(row.get("name") or "", row.get("name") or "")}
            hit = match_published(match_row, existing)
            tier = classify(match_row, existing)
            reject_reason = (REJECTED.get(video_id) or {}).get(row.get("name") or "")
            if reject_reason:
                tier = "X"
            totals[tier] += 1
            published_price = hit["price"] if hit else None
            rows.append({
                "name": row.get("name") or "",
                "price": row.get("price"),
                "priceUnit": row.get("priceUnit") or "",
                "note": (row.get("note") or "").strip(),
                "image": row.get("image") or "",
                "imageTime": row.get("imageTime"),
                "imageStatus": image_status(row),
                "imageAnchored": image_status(row) in STRONG_STATUS,
                "caption": (row.get("imageSelection") or {}).get("caption") or "",
                "needsImageReview": bool(row.get("publishNeedsReview")),
                "tier": tier,
                "rejectReason": reject_reason,
                "publishedAs": hit["name"] if hit else "",
                "publishedPrice": published_price,
                "publishedMatch": hit["match"] if hit else "",
                # 已发布但没价、派生层有价：这条不是「重复」，是可补价的旧行。
                # 派生层价格已知不可信的（PRICE_NOTE_IGNORED）不再提示。
                "priceUpgrade": bool(hit) and published_price is None and row.get("price") is not None
                                and (video_id, row.get("name")) not in PRICE_NOTE_IGNORED,
                "priceConflict": bool(hit) and published_price is not None
                                 and row.get("price") is not None
                                 and float(published_price) != float(row.get("price"))
                                 and (video_id, row.get("name")) not in PRICE_NOTE_IGNORED,
            })
        rows.sort(key=lambda item: (item["tier"], item["name"]))
        counts = {key: sum(1 for item in rows if item["tier"] == key) for key in "PABCDX"}
        stores.append({
            "videoId": video_id,
            "name": store.get("name") or "",
            "status": store.get("status") or "",
            "reviewState": store.get("reviewState") or "",
            "publishedDishes": store.get("dishes") or 0,
            "counts": counts,
            "rows": rows,
        })
    # A 越多的店越先做；同样多时按总条数少（更快看完）排。
    stores.sort(key=lambda item: (-item["counts"]["A"], -item["counts"]["B"], len(item["rows"])))
    return {
        "generatedAt": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "pickVersion": (json.loads((RESULT_DIR / f"{stores[0]['videoId']}.json").read_text(encoding="utf-8-sig")).get("pickedSummary") or {}).get("version") if stores else "",
        "totals": totals,
        "stores": stores,
    }


def main() -> int:
    queue = build()
    QUEUE_OUT.parent.mkdir(parents=True, exist_ok=True)
    QUEUE_OUT.write_text(json.dumps(queue, ensure_ascii=False, indent=1), encoding="utf-8")
    if "--json" in sys.argv:
        print(json.dumps(queue, ensure_ascii=False, indent=1))
        return 0
    totals = queue["totals"]
    total = sum(totals.values())
    print(f"队列：{len(queue['stores'])} 家 / {total} 条  →  {QUEUE_OUT.relative_to(ROOT)}")
    print(f"  P 已发布   {totals['P']:3d} 条（地图上已有同名菜，不用再看）")
    print(f"  A 图有依据 {totals['A']:3d} 条（字幕点名那一帧 + 有价 + 有原话）")
    print(f"  B 候选帧   {totals['B']:3d} 条（候选/已审计帧 + 有价 + 有原话，扫一眼即可）")
    print(f"  C 缺价     {totals['C']:3d} 条（图有依据但没价，要人补）")
    print(f"  D 图没依据 {totals['D']:3d} 条（吃播时段自动帧或没有图）")
    print(f"  X 人工否决 {totals['X']:3d} 条（看过并否决，理由见 REJECTED，不再推荐）")
    upgrades = [(store["name"], row) for store in queue["stores"]
                for row in store["rows"] if row["priceUpgrade"]]
    conflicts = [(store["name"], row) for store in queue["stores"]
                 for row in store["rows"] if row["priceConflict"]]
    print(f"  · 已发布但没价、派生层有价可补：{len(upgrades)} 条")
    print(f"  · 已发布但两边价格不一致：{len(conflicts)} 条")
    if PRICE_NOTE_IGNORED:
        print(f"  · 已知误报已忽略 {len(PRICE_NOTE_IGNORED)} 条（见 PRICE_NOTE_IGNORED，已发布且正确，别动）")
    print("\n先做这 10 家（A 多、条数少）：")
    for store in queue["stores"][:10]:
        c = store["counts"]
        print(f"  {store['name'][:26]:<28} A{c['A']} B{c['B']} C{c['C']} D{c['D']} P{c['P']}  "
              f"（已发布 {store['publishedDishes']} 条 / {store['reviewState']}）")
    print("\n明细：python work/audit_publish_queue.py --json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
