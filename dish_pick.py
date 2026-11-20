"""Pick the dishes that were actually ordered - not every name on screen.

The gate this replaces is a conjunction of *presence*: has a price or a menu
slot, and has a picture. Presence is cheap to detect and impossible to falsify,
so a menu of four sizes becomes four dishes and a video ends up with 108 rows.

This module scores every candidate on **evidence that the blogger ate it**, and
keeps only rows above a threshold. No per-store rule, no fixed count: the
threshold does the work, and a video where nothing was eaten yields nothing.

Evidence and weights
--------------------
``eat``      the candidate's moment falls in a tasting window (``dish_eat``)   +4
``picture``  there is a picture on the row                                    +2
``price``    there is a price                                                 +2
``note``     the blogger says something about taste near it (``dish_note``)   +2
``named``    the name shares characters with the shop name (招牌菜)          +2
``table``    the row came out of a menu table (a price row, not a dish)      -3

Why the shop-name bonus exists: 达达炒鸡 sells 炒鸡, 甘牌烧鹅 sells 烧鹅, 老四季
抻面 sells 抻面. When the shop is named after one dish, that dish is what
everyone orders, and its name often reaches the video only through the title or
the menu - neither of which is a dish row. The bonus is what lets those rows
survive without inventing anything.

Why table rows are penalised: a menu is a price list, not a plate. A row that
only ever existed as a table cell is evidence for a *price*, so it should feed
``price`` of a dish, not become one.

Usage:
    from dish_pick import score, pick
    rows = pick(candidates, windows, segments, shop="达达炒鸡")
"""

import re

THRESHOLD = 6
# Bumped when a rule below changes; ``harvest`` stamps it on the output so a
# cache can tell whether its picked list was produced by the current rules.
PICK_VERSION = "pick-4-caption-anchored-frame"

WEIGHTS = {
    "eat": 4,
    "picture": 2,
    "price": 2,
    "note": 2,
    "named": 2,
    "table": -3,
}

SHOP_NOISE = re.compile(r"(?:店|分店|总店|老店|餐厅|饭店|饭馆|酒楼|食堂|美食城|大酒店|馆|铺|档)")
# Words that appear in shop names but say nothing about the food.
GENERIC = ("美食", "小吃", "特色", "招牌", "正宗", "老字号", "农家", "土菜", "私房")
# Names the OCR hands us that are watermarks, warnings or channel branding. They
# reach the picker because ``dish_eat`` sees 禁止饮酒 next to a tasting window and
# ``dish_note`` finds 香 inside 真探唐仁杰. Neither is a dish.
JUNK = (
    "禁止", "饮酒", "未成年", "真探", "bilibili", "哔哩", "关注", "点赞",
    "投币", "下期", "水印", "字幕", "本店", "提示",
)
PARTICLE = re.compile(r"[的了们吧啊呢哦呀嘛啦哈]")
MIN_NAME = 2
MAX_NAME = 8      # 小份/大份/半只 still fit; anything longer is a sentence
# A menu entry can be long: 中庭现烤宜良小麻鸭, 蟹肉鲜虾虾干酱油炒饭. The extra
# length is only allowed on a row that carries a price, because that is what
# separates a printed dish from a spoken sentence of the same length
# (是我最信赖的美食博主 has neither price nor picture).
LONG_NAME = 12
# A name that starts with an order verb is a sentence the OCR clipped: 来吃海南
# 鸡饭, 我要一份牛肉. The dish is the tail, but guessing which tail is inventing.
VERB_HEAD = re.compile(
    r"^(?:来吃|来一|来份|我要|我点|点了|点个|点一|吃个|吃一|这是|这个|那个|这道|上个|给我|"
    r"请|说|看|问|听|介绍|推荐|尝尝|试)"
)
# 四个人/两份 are counts of people and portions, and an OCR line that carries one
# is a bill, not a dish: 涮羊肉四人 2229 is what four people paid.
HEADCOUNT = re.compile(r"[一二三四五六七八九十两\d]\s*(?:人|位)")
# Characters that name something edible. Only consulted when the name is already
# known to be a piece of the shop's own name, so the list does not have to be
# exhaustive - it only has to separate 烧鹅 (a dish inside 甘牌烧鹅) from 山庄
# (a piece of 湖畔山庄) and 师傅 (a piece of 余师傅鱼生王).
FOOD_CHARS = set(
    "鸡鸭鹅猪牛羊肉鱼虾蟹贝蛤螺鱿鲍参翅肚肝肺腰舌筋蹄爪掌翅腩排骨丸皮丝片丁条块段粒"
    "蛋豆腐菜蔬瓜茄椒葱姜蒜韭芹菇耳笋藕薯芋芽苗花叶奶酥饼包饺馄饨面饭粥粉河米麦粮油"
    "盐酱醋糖蜜果橙柠梅枣栗核仁麻辣椒汤羹锅烤炒炖煮蒸炸煎焖煨焗烧卤腊肠"
)


def shop_stem(shop):
    """The part of a shop name that could name a dish: 达达炒鸡 -> 炒鸡."""
    text = SHOP_NOISE.sub("", shop or "")
    text = re.sub(r"[（(【\[].*?[）)】\]]", "", text)
    return text.strip()


def named_after(name, shop):
    """Is this dish the one the shop is named after?

    Only the *tail* of the shop name counts. A Chinese shop name is
    ``[brand][dish]`` - 达达炒鸡 is 达达 + 炒鸡, 甘牌烧鹅 is 甘牌 + 烧鹅 - so the
    dish is the head noun at the end. Matching anywhere in the stem was the first
    version and it promoted 达达的粉丝 ("Dada's fans") to a signature dish because
    it shares the brand 达达.
    """
    if not name or not shop:
        return False
    if any(word in name for word in GENERIC):
        return False
    stem = shop_stem(shop)
    if not stem:
        return False
    for size in (4, 3, 2):
        if len(stem) >= size and stem[-size:] in name:
            return True
    return False


def shop_fragment(name, shop):
    """Is this name a piece of the shop's own sign rather than a dish?

    The extractor reads names off the same screen as the signboard, so a shop
    called 余师傅鱼生王 yields 师傅 and 东师傅, 湖畔山庄 yields 山庄, 阿波牛肉店
    yields 波牛肉, 好再来饭店 yields 好再来饭. All of them scored well - they sit
    in a tasting window and often next to the bill - and none of them is food.

    The test only fires when the name really is part of the shop name, because
    outside that case the two are unrelated and 烧鹅 must survive:

    * the name is the shop name minus a suffix (好再来饭, 波牛肉) - the shop is
      itself one character longer, which is what a truncated signboard looks like;
    * the name sits inside the shop name and carries no edible character at all
      (山庄, 师傅). 烧鹅 passes on 鹅, 炒鸡 on 鸡.
    """
    stem = shop_stem(shop)
    if not stem or not name:
        return False
    # Compare against the signboard as written, not only against the stem:
    # 好再来饭店 yields 好再来饭, which is the full name minus one character.
    full = re.sub(r"[（(【\[].*?[）)】\]]", "", shop or "").strip()
    for source in {stem, full}:
        if not source:
            continue
        inside = name in source or (len(name) >= 3 and name[1:] in source)
        if not inside:
            continue
        if len(source) - len(name) <= 1:
            return True
        if not (FOOD_CHARS & set(name)):
            return True
    return False


def credible(candidate, shop=""):
    """Is this row a plausible dish name at all?

    The picker is fed every candidate the extractor produced, including rows it
    already knew were garbage. Without this gate the 达达炒鸡 list fills with
    未成年人禁止饮酒 at exactly the threshold, because a watermark inside a
    tasting window scores the same as a dish nobody verified.
    """
    name = (candidate.get("baseName") or candidate.get("name") or "").strip()
    ceiling = LONG_NAME if candidate.get("price") is not None else MAX_NAME
    if not (MIN_NAME <= len(name) <= ceiling):
        return False
    # A name that is a prefix of the shop name is the brand, not a dish:
    # 达达 inside 达达炒鸡, 洪桥 inside 洪桥烤鸡.
    if shop and shop_stem(shop).startswith(name):
        return False
    if shop_fragment(name, shop):
        return False
    # Function words never appear in a dish name; they mean the OCR cut a
    # sentence, not a menu entry (达达的粉丝, 我点了两份).
    if PARTICLE.search(name):
        return False
    if HEADCOUNT.search(name):
        return False
    if any(word.lower() in name.lower() for word in JUNK):
        return False
    if VERB_HEAD.match(name):
        return False
    if re.fullmatch(r"[\d\W_]+", name):
        return False
    return True


def score(candidate, windows=None, segments=None, shop="", note=None, taste=False):
    """Evidence breakdown for one candidate. Returns (total, reasons).

    ``taste`` widens the eating test from "the picture falls inside a tasting
    window" to "the picture belongs to a tasting window" (``dish_eat.taste_window``,
    up to 30 s away). The strict version drops 荣记粉面's four dishes, whose
    plates are shown just before the blogger starts talking about them.
    """
    from dish_eat import inside, taste_window
    from dish_note import note_for

    reasons = []
    total = 0

    moment = candidate.get("imageTime")
    if moment is None:
        moment = candidate.get("sourceTime")
    if moment is None:
        moment = candidate.get("nameEvidenceTime")

    eaten = bool(taste_window(moment, windows)) if taste else inside(moment, windows)
    if eaten:
        total += WEIGHTS["eat"]
        reasons.append("eat")

    if candidate.get("image"):
        total += WEIGHTS["picture"]
        reasons.append("picture")

    if candidate.get("price") is not None:
        total += WEIGHTS["price"]
        reasons.append("price")

    block = note if note is not None else note_for(candidate, segments or [])
    if block.get("status") == "ok":
        total += WEIGHTS["note"]
        reasons.append("note")

    name = candidate.get("baseName") or candidate.get("name") or ""
    if named_after(name, shop):
        total += WEIGHTS["named"]
        reasons.append("named")

    if candidate.get("tableId"):
        total += WEIGHTS["table"]
        reasons.append("table")

    return total, reasons


def pick(candidates, windows, segments, shop="", threshold=THRESHOLD, taste=False):
    """Keep the rows that carry eating evidence, strongest first, de-duplicated."""
    scored = []
    for candidate in candidates or []:
        if not credible(candidate, shop):
            continue
        total, reasons = score(candidate, windows, segments, shop, taste=taste)
        # A review alone is not evidence of a dish: the blogger can describe a
        # dish that never appears, and ASR can invent a recommendation. Require
        # at least one anchor that is about this row - a picture, a price, or a
        # name shared with the shop.
        if not ({"picture", "price", "named"} & set(reasons)):
            continue
        scored.append((total, reasons, candidate))
    scored.sort(key=lambda row: -row[0])

    kept = []
    seen = set()
    for total, reasons, candidate in scored:
        if total < threshold:
            continue
        name = (candidate.get("baseName") or candidate.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        row = dict(candidate)
        row["pickScore"] = total
        row["pickReasons"] = reasons
        kept.append(row)
    if not kept:
        kept = _zero_yield_fallback(scored)
    return kept


def _zero_yield_fallback(scored, threshold=THRESHOLD - 2):
    """Keep a picture-plus-comment row when the video produced nothing at all.

    Some videos never show a tasting sequence - the reviewer just eats with the
    camera on the table - so ``eat`` never fires and every row tops out at
    ``picture`` + ``note`` = 4, two points under the threshold. Returning nothing
    for such a shop is worse than returning a row that has both a plate and a
    sentence about it, as long as it is marked: these rows are never auto-selected
    and always need review. 澳洲牛奶公司 (BV1sKfuBjEB2) is the case that exposed
    this - four real dishes, all scored 4, all dropped.

    The gate stays narrow: only ``picture`` and ``note`` (or a price or the shop
    name) count, table cells are still out, and it only runs when the normal pass
    kept nothing, so no other video changes.
    """
    kept = []
    seen = set()
    for total, reasons, candidate in scored:
        if total < threshold:
            continue
        anchors = {"picture", "note", "price", "named"} & set(reasons)
        if not {"picture", "note"} <= anchors or "table" in reasons:
            continue
        name = (candidate.get("baseName") or candidate.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        row = dict(candidate)
        row["pickScore"] = total
        row["pickReasons"] = reasons
        row["pickFallback"] = "picture-and-note"
        kept.append(row)
    return kept


def harvest(candidates, segments, shop="", windows=None, frame_times=None,
            profiles=None, threshold=THRESHOLD, taste=True, captions=None):
    """The shipped list: eaten dishes, with a picture and the blogger's words.

    ``pick`` decides *whether* a row is a dish. This adds the two things the
    front end needs to show one - an image and a sentence - and does it without
    inventing either:

    * image: the row's own name-anchored shot when it has one, otherwise the
      best frame from the eating window (``dish_shot``), preferring the frame
      whose burned-in caption names the dish;
    * note: the blogger's clauses around the dish, anchored on the picture, or
      on the eating window when the dish has no picture of its own.

    A row that still has no image stays in the list marked ``publishable=False``
    instead of being dropped: it is real evidence, it just cannot be shown yet.
    """
    from dish_eat import eat_windows, taste_window
    from dish_note import note_for
    from dish_shot import attach

    windows = eat_windows(segments) if windows is None else windows
    rows = pick(candidates, windows, segments, shop, threshold, taste=taste)

    for row in rows:
        moment = row.get("imageTime")
        if moment is None:
            moment = row.get("sourceTime")
        window = taste_window(moment, windows)
        if window:
            row["eatWindow"] = [window["start"], window["end"]]
        anchor = row.get("imageTime")
        if anchor is None and window:
            anchor = (window["start"] + window["end"]) / 2.0
        # 评价只能落在"吃这道菜"的那一段里。锚点在窗口尾部时，±15 s 会伸到菜单和
        # 结束语（达达炒鸡 58 s 锚点会把 63 s 的「干脆炒鸡拿来在卖吧」抽进来）。
        # 但窗口内一句都找不到时不能就这么丢掉：全库实测会少 76 条原话（634→558）。
        # 这时退回不裁剪的旧口径，并标明它是窗口外抽到的，别让人以为是吃的时候说的。
        within = (window["start"], window["end"]) if window else None
        block = note_for(row, segments, anchor=anchor, within=within)
        row["noteWindow"] = "eat-window" if within else ""
        if within and not block["text"]:
            fallback = note_for(row, segments, anchor=anchor)
            if fallback["text"]:
                block = fallback
                row["noteWindow"] = "outside-eat-window"
        row["note"] = block["text"]
        row["noteSpans"] = block["spans"]
        row["noteStatus"] = block["status"]
        row["noteHits"] = block["hits"]
        row["imageSource"] = "name-window" if row.get("image") else ""

    if frame_times:
        attach(rows, windows, frame_times, profiles or {}, captions=captions)

    # A price the blogger said out loud, for rows the OCR left unpriced. This
    # runs after ``pick`` on purpose: feeding it into the scorer would change
    # which dishes are kept, and this channel is only meant to complete rows that
    # were already chosen. Hong Kong shops have no menu to read - 荣记粉面 quotes
    # all four prices aloud - and 14 of them were missing from the verified set.
    from dish_note import anchor_time
    from dish_price import apply as apply_spoken_price, default_currency
    apply_spoken_price(rows, segments, anchor_of=anchor_time)

    # An OCR price arrives as a bare number - 330, not 330 HKD. The verified
    # record always names the currency, and leaving it blank makes the reviewer
    # pick one for every row, so it is filled from the video: a Hong Kong
    # location card means the figures on screen are dollars.
    currency = default_currency(segments)
    for row in rows:
        if row.get("price") is not None and not row.get("priceCurrency"):
            row["priceCurrency"] = currency
            row["priceCurrencySource"] = "video-inferred"

    for row in rows:
        row["publishable"] = bool(row.get("image"))
        # A frame taken from the eating window has not been checked by a human;
        # it may show the shop front rather than the plate. It is shown, never
        # published, until somebody confirms it.
        # 零产出兜底收回来的行没有"吃"的证据，只是"有图+有话说"，一律要人看一眼。
        row["publishNeedsReview"] = row.get("imageSource") == "eat-window" or bool(row.get("pickFallback"))
        row["pickVersion"] = PICK_VERSION
    return rows


def harvest_data(data, shop="", scorer=None, workdir=None, taste=True):
    """``harvest`` for a cache-shaped dict - one entry point for every caller.

    Production (``video_analyzer.analyze_video``) and the offline replay
    (``refresh_cached_dishes.store``) must produce the same list, so both go
    through here. Frames needed by the picture fallback are scored through
    ``scorer``, which is cache-backed: a second pass over the same video costs
    nothing.
    """
    from dish_eat import eat_windows
    from dish_note import as_segments
    from dish_shot import frames_in
    from overall_reviews import subtitle_lines

    frame_times = data.get("frameTimes") or {}
    segments = as_segments(subtitle_lines((data.get("ocr") or {}).get("items") or []))
    if not segments:
        segments = (data.get("transcript") or {}).get("segments") or []
    windows = eat_windows(segments)
    profiles = {}
    if scorer is not None and workdir is not None and frame_times:
        images = sorted({image for window in windows for _, image in frames_in(window, frame_times)})
        if images:
            profiles = scorer.score_frames(workdir, images)
    # 逐帧 OCR 文本 = 这一秒画面上写着的字。吃播窗口的配图靠它认菜，比人脸比例可靠：
    # 人脸只回答"有没有人"，字幕回答"这是哪道菜"。
    from dish_shot import caption_reader
    captions = caption_reader((data.get("ocr") or {}).get("items") or [])
    rows = harvest(data.get("dishCandidates") or [], segments, shop=shop, windows=windows,
                   frame_times=frame_times, profiles=profiles, taste=taste, captions=captions)
    return rows, segments, windows
