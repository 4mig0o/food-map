"""Read the verdict on the *shop*, not on one plate.

The review channel already carries candidate segments, but a candidate is a time
window full of sentences, not an opinion: one window is the reaction at the door,
another is the bill, a third is the parting sentence. ``summarize`` ranks them by
how much they read like a judgement of the shop - price against performance,
environment, service, whether they would come back - rather than of a single
dish, and returns the best one as one paragraph.

It never publishes. Everything it returns is a draft: the record keeps its
``needs-verification`` status, and the map labels the paragraph as machine
recognition. That separation is the whole reason this is a separate module from
``overall_reviews`` (which owns the verified channel and its guards).

Usage:
    from store_review import summarize
    draft = summarize(record)          # None when nothing reads like a summary
"""

import re

# What a shop-level conclusion talks about. Money, value, room, service,
# whether to come back - all of it survives without naming a single dish.
STORE_CUES = (
    "性价比", "环境", "服务", "人均", "消费", "价格", "价钱", "收费", "账单",
    "划算", "不贵", "有点贵", "太贵", "值不值", "值得", "排队", "分量", "老板",
    "这家", "店里", "整体", "总体", "总结", "推荐", "再来", "下次", "回头",
    "体验", "氛围", "装修", "干净", "位置", "套餐", "服务费",
)
# A verdict without a subject: still shop-level when it stands at the end.
VERDICT_CUES = ("好吃", "不错", "一般", "普通", "难吃", "惊艳", "失望", "可以", "挺好", "还行", "不推荐")
# Words that make a window about one plate. They do not disqualify it, but a
# window that only has these is a dish note, not a shop review.
DISH_CUES = ("这道", "这盘", "这碗", "这个菜", "口感", "肉质", "嫩", "入味", "咸", "甜", "辣", "鲜")

MIN_CHARS = 30
MAX_CHARS = 900
REPEAT = re.compile(r"(.)\1{3,}")
SENTENCE_END = re.compile(r"[。！？!?…]$")


def _sentences(segment):
    if not isinstance(segment, dict):
        return []
    return [str(item.get("text") or "").strip() for item in segment.get("sentences") or []
            if isinstance(item, dict) and str(item.get("text") or "").strip()]


def paragraph(sentences):
    """One paragraph out of subtitle fragments.

    Subtitle lines are clauses, not sentences, and they carry no punctuation, so
    joining with a bare space reads like a word salad and joining with newlines
    turns a 44-line review into 44 rows. A comma between clauses and a full stop
    at the end is the smallest change that makes it readable; not one character
    of the text itself is touched.
    """
    out = ""
    for part in sentences:
        if not out:
            out = part
            continue
        out += part if SENTENCE_END.search(out) else "，" + part
    if out and not SENTENCE_END.search(out):
        out += "。"
    return out


def score(segment):
    """How much this window reads like a verdict on the shop."""
    sentences = _sentences(segment)
    if not sentences:
        return None
    text = "".join(sentences)
    if not text:
        return None
    total = 0.0
    reasons = []

    hits = [cue for cue in STORE_CUES if cue in text]
    if hits:
        total += min(len(hits), 4) * 2.0
        reasons.append("谈到" + "、".join(hits[:3]))
    verdicts = [cue for cue in VERDICT_CUES if cue in text]
    if verdicts:
        total += 1.5
        reasons.append("有明确结论（" + "、".join(verdicts[:2]) + "）")

    dishes = [cue for cue in DISH_CUES if cue in text]
    if dishes and not hits:
        # Only dish words: this is the note that already lives on a dish row.
        total -= 3.0
        reasons.append("只谈单道菜")

    length = len(text)
    if MIN_CHARS <= length <= 400:
        total += 2.0
        reasons.append(f"长度 {length} 字")
    elif length < MIN_CHARS:
        total -= 2.0
        reasons.append(f"过短（{length} 字）")
    elif length > MAX_CHARS:
        total -= 1.0
        reasons.append(f"过长（{length} 字）")

    short = sum(1 for item in sentences if len(item) <= 2)
    if sentences and short / len(sentences) > 0.4:
        total -= 2.0
        reasons.append("碎句过多")
    if REPEAT.search(text):
        total -= 1.5
        reasons.append("有重复乱码")

    return {"score": round(total, 2), "reasons": reasons, "text": paragraph(sentences),
            "chars": length, "sentences": sentences,
            "startTime": segment.get("startTime"), "endTime": segment.get("endTime")}


def summarize(record, minimum=4.0):
    """The best shop-level paragraph in a review record, or ``None``.

    ``minimum`` sits above the "only dish words" (-3) and "too short" (-2)
    penalties, so a record whose candidates are all one-liners returns ``None``
    instead of a plausible-looking non-answer. 4.0 is one store-level cue plus a
    usable length: 人均/服务/环境 with no verdict yet is still worth showing as a
    draft, and the 22 records that land exactly there are all shop-level after
    reading them.
    """
    best = None
    for segment in record.get("candidates") or []:
        scored = score(segment)
        if scored is None:
            continue
        if best is None or scored["score"] > best["score"]:
            best = scored
    if best is None or best["score"] < minimum:
        return None
    return {
        "status": "candidate",
        "text": best["text"],
        "sentences": best["sentences"],
        "startTime": best["startTime"],
        "endTime": best["endTime"],
        "score": best["score"],
        "chars": best["chars"],
        "reasons": best["reasons"],
    }
