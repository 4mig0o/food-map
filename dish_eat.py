"""When is the blogger actually eating?

The gate in ``dish_tier`` is "has a price or a menu slot, and has a picture".
That is a statement about what the video *shows*, so every menu row and every
passing plate qualifies - 达达炒鸡 ends up with 108 candidates for one pan of
chicken. The user's requirement is narrower: only the dishes that were ordered
and eaten.

Eating is a *time* property before it is a visual one. People talk while they
eat, and the talk is dense with the vocabulary of tasting. So this module finds
the stretches of the video where tasting language is being spoken - ``eat
windows`` - and a dish is then judged by whether it falls inside one of them.

What counts as eating
---------------------
Two kinds of evidence, both from speech (voice or burned-in subtitles):

    action  吃/尝/夹/咬/嚼/入口/第一口/下饭 - the act itself
    verdict 麻辣/嫩/酥/入味/不错/惊艳 - the judgement that follows the act

A window opens on an ``action`` clause and stays open while ``verdict``
clauses keep arriving within ``GAP`` seconds. A verdict with no action anywhere
near it (a menu read out loud, a summary at the end) does not open a window: the
whole point is to tell "he is eating this" apart from "he is talking about food".

Why not the picture
-------------------
The obvious signal - a close-up with no face - was measured and rejected in
§9e of the handoff: the frame where the blogger lifts chicken to his mouth is
labelled ``person-shot`` (faceRatio 0.056), because his face is in it. Requiring
a faceless frame would drop the single most reliable eaten-dish shot in the
corpus. Speech does not have that failure mode.

Usage:
    from dish_eat import eat_windows, inside
    windows = eat_windows(transcript["segments"])
    inside(48.0, windows)     # True
"""

import re

GAP = 6.0           # seconds of verdict-talk that keep a window open
MIN_WINDOW = 6.0    # anything shorter is a single interjection, not a dish
PAD = 3.0           # a dish is already on the table before the first word

ACTION = re.compile(
    r"(?:吃|尝|夹|咬|嚼|喝|入口|第一口|下饭|拌饭|配饭|来一口|整一口|整块|"
    r"啃|吸|嗦|扒拉|盛|舀)"
)
# Words that make a clause a verdict even without an action verb nearby: the
# blogger is reporting on something already in his mouth.
VERDICT = re.compile(
    r"(?:麻辣|香辣|酸辣|入味|够味|回甘|酱香|焦香|筋道|紧实|多汁|爆汁|"
    r"肥而不腻|好吃|不错|一般|难吃|惊艳|失望|太贵|划算|地道|正宗|绝了|"
    r"还行|偏咸|偏淡|(?:很|挺|太|有点|有些|比较|特别|非常|不够|不)[麻辣鲜香甜咸酸苦嫩柴滑脆酥软绵糯韧弹干])"
)
# Menus read aloud, prices, logistics - these mention food without anyone eating.
NOT_EATING = re.compile(
    r"(?:[¥￥]\s*\d|\d+\s*(?:元|块|块钱|毛|角)|人均|一共|总共|花了|"
    r"几点|关门|开门|营业|地址|导航|停车|排队|预约|电话|微信|关注|点赞|投币|"
    r"下期|视频|镜头|拍摄|房租|生意|多少钱|什么价)"
)
QUESTION = re.compile(r"(?:吗|呢|什么|怎么|为啥|是不是|有没有|怎么可能)\s*$|怎么可能")
BROKEN = re.compile(r"(.)\1{3,}")
SPLIT = re.compile(r"[，,。.!！?？；;、\s]+")


def _clauses(segment):
    """[(text, start, end)] with time interpolated inside the paragraph."""
    text = (segment.get("text") or "").strip()
    start = float(segment.get("start") or 0.0)
    end = float(segment.get("end") or start)
    span = max(end - start, 0.0)
    total = max(len(text), 1)
    rows = []
    for match in re.finditer(r"[^，,。.!！?？；;、\s]+", text):
        piece = match.group()
        if len(piece) < 2:
            continue
        cstart = start + span * (match.start() / total)
        cend = start + span * (match.end() / total)
        rows.append((piece, round(cstart, 2), round(cend, 2)))
    return rows


def _usable(text):
    if BROKEN.search(text) or QUESTION.search(text):
        return False
    return not NOT_EATING.search(text)


def eat_windows(segments, gap=GAP, min_length=MIN_WINDOW):
    """Stretches of speech where the blogger is tasting something.

    Returns ``[{"start", "end", "actions", "verdicts"}]``, merged and sorted.

    ``gap`` is deliberately small. Merging on 20 s produced windows covering 46%
    of a video's runtime (speech) and 68% (subtitles) - i.e. "the whole episode
    is one meal", which cannot tell a menu row from a plate. Verdict talk is
    continuous while somebody is eating; a long gap means a new subject.
    """
    marks = []
    for segment in segments or []:
        for text, start, end in _clauses(segment):
            if not _usable(text):
                continue
            action = bool(ACTION.search(text))
            verdict = bool(VERDICT.search(text))
            if not action and not verdict:
                continue
            marks.append({"start": start, "end": end, "action": action, "verdict": verdict, "text": text})
    marks.sort(key=lambda m: m["start"])

    windows = []
    for mark in marks:
        if windows and mark["start"] - windows[-1]["end"] <= gap:
            current = windows[-1]
            current["end"] = max(current["end"], mark["end"])
            current["actions"] += int(mark["action"])
            current["verdicts"] += int(mark["verdict"])
            current["texts"].append(mark["text"])
        else:
            windows.append({
                "start": mark["start"], "end": mark["end"],
                "actions": int(mark["action"]),
                "verdicts": int(mark["verdict"]),
                "texts": [mark["text"]],
            })

    kept = []
    for window in windows:
        # A window with no action verb is somebody talking about food, not
        # eating it: a menu read aloud, a closing summary, a comparison.
        if not window["actions"]:
            continue
        start = round(max(window["start"] - PAD, 0.0), 2)
        end = round(window["end"] + PAD, 2)
        # Judge the padded span: "我尝一口" is two seconds spoken but the plate is
        # on screen for eight, and a two-second rule would throw it away.
        if end - start < min_length and not window["verdicts"]:
            continue
        kept.append({
            "start": start,
            "end": end,
            "actions": window["actions"],
            "verdicts": window["verdicts"],
            "texts": window["texts"][:6],
        })
    return kept


def inside(moment, windows):
    """Is this moment inside an eating window?"""
    if moment is None:
        return False
    for window in windows or []:
        if window["start"] <= moment <= window["end"]:
            return True
    return False


def window_of(moment, windows):
    """The window containing this moment, or None."""
    if moment is None:
        return None
    for window in windows or []:
        if window["start"] <= moment <= window["end"]:
            return window
    return None


TASTE_GAP = 30.0    # how far a judgement window may sit from the dish's name


def taste_window(moment, windows, max_gap=TASTE_GAP):
    """The window where a dish is being *judged*, which may not be where it is named.

    Ordering and tasting are usually two separate stretches of speech. 达达炒鸡
    names the dish while the shop front is on screen - ``你请我吃炒鸡`` at
    26.85-39.0 s, seven action verbs and not one judgement - and only comments on
    it from 41.0 s: ``跟山东的不太一样，味道是麻辣``. Anchoring on the naming
    window puts the picture on a shop sign.

    So: keep the containing window when it already carries a verdict; otherwise
    take the nearest verdict-carrying window within ``max_gap``. If there is
    none, fall back to the containing window - a video may simply never judge
    the dish, and noise is better than a fabricated match.
    """
    if moment is None:
        return None
    inside = [window for window in windows or [] if window["start"] <= moment <= window["end"]]
    if inside and inside[0].get("verdicts"):
        return inside[0]

    best = None
    for window in windows or []:
        if not window.get("verdicts"):
            continue
        if window["start"] <= moment <= window["end"]:
            distance = 0.0
        else:
            distance = min(abs(window["start"] - moment), abs(window["end"] - moment))
        if distance <= max_gap and (best is None or distance < best[0]):
            best = (distance, window)
    if best:
        return best[1]
    return inside[0] if inside else None
