"""The blogger's own words about one dish.

Why this module exists
----------------------
The product promise is "只收录博主点的菜" - a dish is published only when it has a
close-up, a price, *and* the blogger's own comment about how it tastes. The
first two existed; the third never did. ``dish_evidence.py:643`` writes
``"description": ""`` as a literal, so across 2 690 candidates in 181 caches only
82 carry any review text at all. Of the 171 dishes currently on the map, 67 have
one (39%) - and those were typed by hand.

So the missing piece is not a filter, it is a reader: take the transcript
segments that sit next to the dish's picture and keep the ones that actually
describe eating it.

What counts as a note
---------------------
A segment is a note when it carries a sensory judgement - taste, texture, heat,
portion, value - rather than logistics. ``麻辣``, ``鲜辣椒香``, ``肉质偏嫩``,
``味道确实不错`` are notes. ``两个人一百五``, ``晚上几点关门``, ``我点了一份`` are not:
they are price, opening hours and ordering, which the price channel already owns.

The window
----------
Notes are spoken while the dish is on screen, not while its name is read off a
menu. The anchor is therefore the *picture* time when there is one, and the
name's own time only as a fallback: a menu row at 60 s and the comment at 45 s
belong together, but the caption time alone would miss it. ``RADIUS`` is 15 s
because that is the span measured on 达达炒鸡 - 麻辣 at 44 s, 味道确实不错 at 54 s,
one continuous comment around one pan of chicken.

Why the segment is split again
------------------------------
Whisper returns paragraphs, not sentences: the first segment of 达达炒鸡 is 30 s
long and mixes the shop's backstory with the order. Keeping it whole would paste
"网红店可以去" onto a dish. ``clauses`` cuts on Chinese punctuation and on length,
which is enough to isolate ``里面那个辣是鲜辣椒香的`` from its neighbours.

Usage:
    from dish_note import note_for
    result = note_for(candidate, transcript["segments"])
    # {"text": "...", "spans": [[44.0, 46.0]], "status": "ok", "hits": [...]}
"""

import re

RADIUS = 15.0            # seconds either side of the anchor; see the docstring
MAX_CLAUSE = 28          # characters; longer clauses are cut, not kept whole
MIN_CLAUSE = 4           # "好" and "行" are answers, not reviews
MAX_NOTES = 3            # three clauses is already a long review for this corpus
GLUE = 1.2               # seconds; subtitle fragments closer than this are one line
MAX_LINE = 40            # characters; longer subtitle lines are overlays, not speech
WITHIN_PAD = 2.0         # seconds; slack when clipping the review to the eating window

# Sensory vocabulary. Split into strong and weak, because a single character is
# not evidence: 鲜 appears in 新鲜, 海鲜, 朝鲜 and in half the ASR garbage this
# corpus contains (``鲜鲜鲜鲜鲜``). A strong word is two characters or more and
# says something specific; a weak one only counts when the clause has two of
# them (``辣`` + ``香``) or one of them sits in a judgement frame (``很辣``).
STRONG = (
    "麻辣", "香辣", "酸辣", "入味", "够味", "清淡", "重口", "回甘", "酱香",
    "焦香", "油香", "筋道", "紧实", "多汁", "爆汁", "肥而不腻", "分量",
    "份量", "好吃", "不错", "一般", "难吃", "惊艳", "失望", "推荐", "划算",
    "不值", "太贵", "便宜", "地道", "正宗", "绝了", "还行", "偏咸", "偏淡",
)
WEAK = (
    "麻", "辣", "鲜", "香", "甜", "咸", "酸", "苦", "腥", "膻", "臭",
    "嫩", "柴", "老", "滑", "脆", "酥", "软", "绵", "糯", "韧", "弹",
    "干", "足", "少",
)
SENSORY = STRONG + WEAK
# Judgement frames that make a single character count: 很辣 / 有点辣 / 太辣 / 不辣.
FRAME = re.compile(r"(?:很|挺|太|有点|有些|比较|特别|非常|不够|不|发)\s*[麻辣鲜香甜咸酸苦腥膻臭嫩柴滑脆酥软绵糯韧弹干]")
# ASR collapse: 鲜鲜鲜鲜鲜 and 一百汽软 style runs are not speech.
BROKEN = re.compile(r"(.)\1{3,}")
# A question is not a review. ``她们家好吃吗`` matches 好吃 and says nothing.
QUESTION = re.compile(r"(?:吗|呢|什么|怎么|为啥|是不是|有没有|怎么可能)\s*$|怎么可能|好不好")

# Logistics that must not be mistaken for a review even when a sensory word sits
# nearby (``这个价格很实在`` is about money, not about the dish).
PRICE_ONLY = re.compile(r"(?:[¥￥]\s*\d|\d+\s*(?:元|块|块钱|毛|角)|人均|一共|总共|花了)")
LOGISTICS = re.compile(
    r"(?:几点|关门|开门|营业|地址|导航|停车|排队|预约|电话|微信|关注|点赞|投币|"
    r"下期|视频|镜头|拍摄|老板|开店|几年|多少年|一个月|房租|生意)"
)

SPLIT = re.compile(r"[，,。.!！?？；;、\s]+")
# Channel branding is burned into the subtitle line and OCR merges it into the
# sentence: ``真探唐仁杰还行挺好吃``. It is not speech, so it is cut out of the
# quote - nothing else in the clause is touched.
WATERMARK = re.compile(r"(?:真探唐仁杰|真探唐仁|唐仁杰|哔哩哔哩|bilibili|bilibil\w*|\bbil+\b|\bbl\b)", re.I)


def clauses(segment):
    """Split one Whisper segment into review-sized pieces.

    Returns ``[(text, start, end)]``. Whisper gives one span per paragraph, so a
    30 s segment would put every clause at 0-30 s and make "which comment is
    closest to the plate" meaningless. The clause time is therefore interpolated
    by character position inside the segment: an estimate, and labelled as one in
    the docstring, but far closer than the paragraph bounds.
    """
    text = (segment.get("text") or "").strip()
    start = float(segment.get("start") or 0.0)
    end = float(segment.get("end") or start)
    span = max(end - start, 0.0)
    total = max(len(text), 1)
    out = []
    cursor = 0
    for match in re.finditer(r"[^，,。.!！?？；;、\s]+", text):
        piece = match.group()
        base = match.start()
        # Cut over-long runs, keeping the character offset so the time stays sane.
        for offset in range(0, len(piece), MAX_CLAUSE):
            chunk = piece[offset:offset + MAX_CLAUSE]
            if len(chunk) < MIN_CLAUSE:
                continue
            cstart = start + span * ((base + offset) / total)
            cend = start + span * ((base + offset + len(chunk)) / total)
            out.append((chunk, round(cstart, 2), round(cend, 2)))
        cursor = match.end()
    return out


def sensory_hits(text):
    """Which sensory words this clause uses, deduplicated and order-preserving."""
    found = []
    for word in SENSORY:
        if word in text and word not in found:
            found.append(word)
    return found


def score_clause(text):
    """0 means "not a review". Anything above 0 is usable; higher is more specific."""
    if BROKEN.search(text):
        return 0, []
    if QUESTION.search(text) or text.endswith(("吗", "呢")):
        return 0, []
    strong = [w for w in STRONG if w in text]
    weak = [w for w in WEAK if w in text]
    framed = bool(FRAME.search(text))
    # One character alone proves nothing; two, or one inside a judgement frame,
    # is the smallest thing a human would read as an opinion.
    if not strong and not (len(weak) >= 2 or framed):
        return 0, []
    hits = sensory_hits(text)
    if PRICE_ONLY.search(text):
        return 0, []
    if LOGISTICS.search(text):
        return 0, []
    value = 2 * len(strong) + len(weak) + (2 if framed else 0)
    if len(text) >= 8:
        value += 1
    return value, hits


def anchor_time(candidate, windows=None):
    """When was this dish actually on screen?

    Order matters. A dish that was eaten has a picture time; a caption time can
    sit a minute away on a menu screen (达达炒鸡: 名称 27.75 s, 价目表 60.5 s,
    评论 44-54 s). Using the caption would pick up the wrong paragraph.
    """
    for key in ("imageTime", "eatTime", "time"):
        value = candidate.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    if windows:
        best = None
        for window in windows:
            start, end = window.get("start"), window.get("end")
            if start is None or end is None:
                continue
            if best is None or (end - start) > (best[1] - best[0]):
                best = (float(start), float(end))
        if best:
            return (best[0] + best[1]) / 2
    value = candidate.get("sourceTime")
    return float(value) if isinstance(value, (int, float)) else None


def as_segments(cues):
    """Turn burned-in subtitle lines into segment-shaped rows.

    ``overall_reviews.subtitle_stream`` returns one row per *frame-level* line,
    not per sentence: 达达炒鸡 yields 262 rows whose texts are 2-6 characters
    (``网红店``, ``可以去``). Two things have to happen before a reader can use
    them - read the right field names, and glue consecutive fragments back into
    a sentence. Fragments merge while they are within ``GLUE`` seconds of each
    other and the run stays under ``MAX_CLAUSE`` characters.

    Measured on the 67 hand-written reviews, subtitles trace back 24% of them
    against the voice track's 18%, which is why both channels are accepted here.
    """
    rows = []
    for cue in cues or []:
        start = cue.get("time", cue.get("startTime"))
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            continue
        end = cue.get("endTime", cue.get("end"))
        text = (cue.get("text") or "").strip()
        if not text:
            continue
        rows.append({"start": float(start), "end": float(end) if isinstance(end, (int, float)) else float(start), "text": text})
    rows.sort(key=lambda r: r["start"])
    # A burned-in subtitle line is short. Anything long is a comment overlay or a
    # danmaku block the OCR picked up (达达炒鸡 carries a 200-character viewer
    # letter burned over the first ten seconds), and feeding that to a reader
    # produces reviews nobody said.
    rows = [r for r in rows if len(r["text"]) <= MAX_LINE]

    glued = []
    for row in rows:
        if glued:
            last = glued[-1]
            close = row["start"] - last["end"] <= GLUE
            fits = len(last["text"]) + len(row["text"]) <= MAX_CLAUSE
            if last["text"].endswith(row["text"]) or row["text"] in last["text"]:
                continue                      # same line, grown by one frame
            if close and fits:
                last["text"] += row["text"]
                last["end"] = max(last["end"], row["end"])
                continue
        glued.append(dict(row))
    for index, row in enumerate(glued):
        if row["end"] <= row["start"]:
            nxt = glued[index + 1]["start"] if index + 1 < len(glued) else row["start"] + 2.0
            row["end"] = max(nxt, row["start"] + 0.5)
    return glued


def note_for(candidate, segments, radius=RADIUS, limit=MAX_NOTES, anchor=None, within=None):
    """Build the review block for one candidate, or explain why there is none.

    ``anchor`` overrides the timing guess. A dish named on a menu page and eaten
    a minute later has no picture time at all, so the caller passes the middle
    of the eating window instead: the comment is spoken over the plate, which is
    the only moment that means anything here.

    ``within`` clips the search to the eating window itself (plus ``WITHIN_PAD``).
    A plain ±RADIUS around a late anchor reaches past the meal into the menu and
    the sign-off: 达达炒鸡 anchored at 58 s picks up 「干脆炒鸡拿来在卖吧」 from
    63 s, which is the blogger reading a menu line, not tasting anything.
    """
    anchor = anchor if anchor is not None else anchor_time(candidate, candidate.get("windows"))
    if anchor is None:
        return {"text": "", "spans": [], "status": "no-anchor", "hits": []}

    low = high = None
    if within:
        start, end = within
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
            low, high = float(start) - WITHIN_PAD, float(end) + WITHIN_PAD

    scored = []
    for segment in segments or []:
        start = float(segment.get("start") or 0.0)
        end = float(segment.get("end") or start)
        if end < anchor - radius or start > anchor + radius:
            continue
        if low is not None and (end < low or start > high):
            continue
        for text, cstart, cend in clauses(segment):
            value, hits = score_clause(text)
            if value <= 0:
                continue
            # Closer clauses win ties: the review is spoken over the plate.
            distance = abs(((cstart + cend) / 2) - anchor)
            scored.append((value, -distance, cstart, cend, text, hits))

    if not scored:
        return {"text": "", "spans": [], "status": "empty", "hits": []}

    scored.sort(key=lambda row: (row[1], row[2]))   # time order, closest first
    scored.sort(key=lambda row: -row[0])            # then by strength
    picked = scored[:limit]
    picked.sort(key=lambda row: row[2])             # present chronologically

    seen = set()
    parts = []
    spans = []
    hits = []
    for _, _, start, end, text, clause_hits in picked:
        text = WATERMARK.sub("", text).strip(" ，,")
        if len(text) < MIN_CLAUSE or text in seen:
            continue
        seen.add(text)
        parts.append(text)
        spans.append([round(start, 1), round(end, 1)])
        for word in clause_hits:
            if word not in hits:
                hits.append(word)

    return {
        "text": "，".join(parts),
        "spans": spans,
        "status": "ok",
        "hits": hits,
    }
