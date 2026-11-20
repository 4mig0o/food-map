"""Propose a frame from the eating window when no name-anchored shot exists.

The picture channel is anchored to the moment a dish's *name* appears. That is
right for a dish introduced on camera ("这是我们的招牌炒鸡") and wrong for every
dish named on a menu page and eaten a minute later. 达达炒鸡 is the clean case:
the name is read at 27.75 s while the shop front and menu board are up, and the
pan of chicken is on the table from 42 s to 56 s. The name-anchored episode ends
at 26.75 s, so no candidate gets a picture - 108 candidates, zero images.

This module answers a narrower question: given an eating window, which frame is
the least bad evidence of the dish? The answer is a real frame from the video,
never a crop, a stock photo or a composite - the product promise is
traceability, and a picture that cannot be pointed back to a timestamp is worse
than no picture.

What this module does NOT do
----------------------------
It does not decide whether the frame *contains food*. There is no dish detector
in this pipeline, only a face detector, and the difference matters: the frame at
28.25 s in 达达炒鸡 is the shop front with a person standing in it, and YuNet
scores the face at 0.0018 because the person is small - i.e. ``faceRatio`` ranks
a shop sign above a plate held to the camera. Ordering by lowest face ratio is
therefore the best available guess and nothing more.

So the output is a **proposal**, never a decision: ``imageSelection.status`` is
``eat-window-proposal`` and ``manualReviewRequired`` is always true. Calling it
a close-up would be a claim this pipeline cannot support, and shipping an
unverified frame as a dish photo is exactly the invention the project forbids.
"""

import re

DETAIL_FACE = 0.02      # kept for parity with dish_images; not used as a label
TABLE_FACE = 0.08       # above this the frame is dominated by a talking head
MAX_FRAMES = 80         # cap per window; a 40 s window samples at 0.5 s
CAPTION_GAP = 0.6       # a caption belongs to the frame it was OCR'd from

# OCR of the same dish name differs by a character all the time (`仔姜肉丝30块`
# reads clean, `鸭肠小份15` loses the bracket). Punctuation and spacing are noise
# in every case, so both sides are flattened before comparing.
_NOISE = re.compile(r"[\s·・,，。!！?？、:：;；'\"“”‘’()（）\[\]【】<>《》]")
_VARIANT = re.compile(r"[（(][^）)]{0,12}[）)]")
# A caption carrying a figure is the editor's dish card, not the narration:
# `仔姜肉丝30块`, `面包羊腿 198`. Those frames are the ones the producer chose to
# stand for the dish.
MONEY = re.compile(r"\d+\s*(?:元|块|港币|港元|￥|¥|\$)|\d{2,}")
# 门店招牌上的字。郝大妈餐厅 7 s 字幕念的是「吃豆腐煎牛肉」，画面却是蓝底黄字的
# 「餐厅 订餐 洗手间」门头——菜名对上了，画面完全不是菜。
SIGN = re.compile(r"欢迎光临|welcome|订餐|洗手间|停车|营业|外卖|地址|电话|导航|"
                  r"门牌|分店|本店|扫码|WiFi|wifi|营业时间|餐厅|饭店", re.I)


def frames_in(window, frame_times):
    """[(time, image)] for every timeline frame inside the window, in order."""
    if not window or not frame_times:
        return []
    start = float(window.get("start") or 0.0)
    end = float(window.get("end") or start)
    rows = []
    for image, moment in frame_times.items():
        if not isinstance(moment, (int, float)) or isinstance(moment, bool):
            continue
        if start <= float(moment) <= end:
            rows.append((float(moment), image))
    rows.sort()
    return rows


def _sample(rows, limit):
    """Evenly thin a long run so a 50 s window does not score 100 frames."""
    if len(rows) <= limit:
        return rows
    step = len(rows) / float(limit)
    return [rows[min(len(rows) - 1, int(index * step))] for index in range(limit)]


def caption_reader(cues):
    """``caption_at(moment)`` from per-frame OCR rows (``ocr.items``).

    The pipeline already OCRs every timeline frame, and the text it finds is
    what the video is saying on screen at that instant - the narration, and the
    dish cards the editor overlays (`萝卜酸菜炒粉皮 ￥19`). That text is a much
    better anchor than a face detector, because it is the producer naming the
    dish rather than a proxy for "probably food".

    Returns ``None`` when there are no cues, so callers can pass it straight
    through.
    """
    rows = []
    for cue in cues or []:
        moment = cue.get("time")
        if not isinstance(moment, (int, float)) or isinstance(moment, bool):
            continue
        text = str(cue.get("text") or "")
        if text:
            rows.append((float(moment), text))
    if not rows:
        return None
    rows.sort()

    def at(moment, gap=CAPTION_GAP):
        best = ""
        best_gap = gap
        for stamp, text in rows:
            distance = abs(stamp - float(moment))
            if distance <= best_gap:
                best_gap = distance
                best = text
            elif stamp > moment + gap:
                break
        return best

    return at


def flatten(text):
    """Caption and dish name normalised to the same alphabet."""
    return _NOISE.sub("", _VARIANT.sub("", str(text or "")))


def names_dish(caption, name):
    """Does ``caption`` carry this dish's name?

    Full name only, plus the single clipped character that OCR loses at either
    end (`三十栋炒卤肉` read as `炒卤肉`). Deliberately not "shares three
    characters": 烤鸡 and 炸鸡 would then claim each other's cards, and the point
    of this anchor is to be exact enough to trust.
    """
    body = flatten(caption)
    target = flatten(name)
    if len(target) < 2 or not body:
        return False
    if target in body:
        return True
    if len(target) >= 4 and (target[1:] in body or target[:-1] in body):
        return True
    return False


def choose(window, frame_times, profiles, limit=MAX_FRAMES, caption_at=None,
           name="", blocked=(), used=()):
    """Least-bad frame in an eating window, or None when the window has none.

    Returns ``{"image", "time", "reason", "faceRatio", "sharpness", "relief"}``.
    ``relief`` is ``clear`` when no face is in the frame at all, ``table`` when a
    face occupies under ``TABLE_FACE``, ``crowded`` otherwise - a description of
    the obstruction, not a verdict on the food.

    Three things decide the order, strongest first:

    1. **the caption names this dish** - the editor put the name on screen while
       the plate was up. This is the only signal in the pipeline that knows
       *which* dish a frame shows; face ratio only knows whether a person is in
       it.
    2. **the caption names no other dish** - a frame whose caption reads
       `萝卜酸菜炒粉皮 $19` belongs to that dish, not to 三十栋炒卤肉, which was
       the one being picked before.
    3. face ratio and sharpness, as before.

    ``used`` lists images already taken by another dish in the same video: two
    rows sharing one photo reads as a bug even when both are real.
    """
    rows = _sample(frames_in(window, frame_times), limit)
    already = set(used or ())
    others = [item for item in (blocked or ()) if item and flatten(item) != flatten(name)]
    scored = []
    for moment, image in rows:
        profile = (profiles or {}).get(image) or {}
        if profile.get("blackFrame"):
            continue
        caption = caption_at(moment) if caption_at else ""
        mine = names_dish(caption, name) if name else False
        theirs = not mine and any(names_dish(caption, item) for item in others)
        face = profile.get("faceRatio")
        # 字幕点到菜名、但画面对着一张脸（山庄猪杂 252 s：「猪杂」压在主持人特写上），
        # 或者对着一块门头招牌（郝大妈餐厅 7 s：「吃豆腐煎牛肉」配「餐厅 订餐」），
        # 都不是这道菜的照片。排到中性帧后面去。
        crowded = face is not None and face >= TABLE_FACE
        sign = bool(SIGN.search(caption))
        scored.append({
            "image": image,
            "time": round(moment, 2),
            "faceRatio": face,
            "sharpness": profile.get("sharpness") or 0.0,
            "caption": caption,
            "tier": 3 if theirs else 2 if mine and (crowded or sign) else 0 if mine else 1,
            "card": 0 if mine and MONEY.search(caption) else 1,
            "used": 1 if image in already else 0,
        })
    if not scored:
        return None

    # A frame with no face score is unscored, not faceless: rank it with the
    # crowded ones instead of letting -1 win.
    def rank(row):
        face = row["faceRatio"] if row["faceRatio"] is not None else 1.0
        return (row["tier"], row["card"], row["used"], face, -row["sharpness"])

    best = min(scored, key=rank)
    face = best["faceRatio"] or 0.0
    best["relief"] = "clear" if best["faceRatio"] == 0 else "table" if face < TABLE_FACE else "crowded"
    best["reason"] = "caption" if best["tier"] == 0 else "caption-crowded" if best["tier"] == 2 else "eat-window"
    return best


def attach(rows, windows, frame_times, profiles, captions=None):
    """Fill ``image`` on harvested rows that have none, in place. Returns count.

    ``captions`` is ``caption_reader(ocr.items)`` - the per-frame text the video
    is showing. Without it this falls back to the old face-ratio-only choice.
    """
    from dish_eat import window_of

    caption_at = captions if callable(captions) else None
    # Every dish the video claims: a frame whose caption names one of them is
    # that dish's card, and must not be reused for another.
    names = [str(row.get("name") or "") for row in rows]
    taken = {row.get("image") for row in rows if row.get("image")}
    filled = 0
    for row in rows:
        if row.get("image"):
            continue
        window = None
        if row.get("eatWindow"):
            window = {"start": row["eatWindow"][0], "end": row["eatWindow"][1]}
        if window is None:
            moment = row.get("imageTime")
            if moment is None:
                moment = row.get("sourceTime")
            window = window_of(moment, windows)
        if window is None:
            continue
        shot = choose(window, frame_times, profiles, caption_at=caption_at,
                      name=row.get("name") or "", blocked=names, used=taken)
        if not shot:
            continue
        row["image"] = shot["image"]
        row["imageTime"] = shot["time"]
        row["imageSource"] = "eat-window"
        row["shot"] = shot
        taken.add(shot["image"])
        anchored = shot["reason"] == "caption"
        row["imageSelection"] = {
            "status": "caption-anchored" if anchored else "eat-window-proposal",
            "reason": ("字幕在这一帧出现了菜名，是从吃播时段里按字幕挑出的候选，仍需人工确认。"
                       if anchored else "从吃播时段自动截取，是否可作为主图需人工确认。"),
            "evidenceTime": shot["time"],
            "caption": shot.get("caption") or "",
            "faceRatio": shot["faceRatio"],
            "relief": shot["relief"],
            "manualReviewRequired": True,
        }
        filled += 1
    return filled
