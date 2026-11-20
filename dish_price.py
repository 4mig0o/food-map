"""A price the blogger says out loud, next to the dish's name.

Why this module exists
----------------------
Prices reach the map through OCR: a number box next to a label box, or a bare
figure the extractor happened to see near the name. That works for mainland
menus and not at all for the Hong Kong shops, where the blogger says the money
instead of showing a menu: ``大杂54``, ``鸡翅尖30（港币）``, ``油盐焗腌仔蟹680``.

The four Hong Kong shops in the hand-verified set (甘牌烧鹅, 荣记粉面, 爱文生,
金东大小厨) carry 14 prices that the machine misses - and every one of them was
typed from the same sentence the subtitles already contain. The price is not
missing from the video, it is missing from the channel.

What counts as a spoken price
-----------------------------
A number that sits *against the dish name in one clause*, with either a
currency marker (``￥``, ``港币``, ``元``) or nothing but a short piece of glue
between the name and the figure. Nothing else. In particular:

* a total is not a price - ``三个人港币887``, ``这顿港币是887``, ``人均大几十``
  are the bill, and the whole clause is rejected rather than guessed at;
* a quantity is not a price - ``一份``, ``两只``, ``三条`` read as counts;
* a watermark is not a price - this corpus is full of ``PNS-160`` and
  ``VS-160`` burned into the corner, and OCR merges them into the subtitle line;
* a masked figure is not a price - the platform blurs the money in some videos
  (``10？？``, ``*023``), and half a number is worse than none.

The channel only ever *fills a gap*: a dish that already carries an OCR price is
never overwritten, so adding this cannot move a single existing row.

Usage:
    from dish_price import spoken_price
    found = spoken_price("大杂", segments, anchor=36.5)
    # {"price": 54.0, "currency": "HKD", "text": "...", "time": 36.5, "status": "ok"}
"""

import re

RADIUS = 20.0        # seconds either side of the anchor
WITHIN_PAD = 2.0     # slack when clipping to the eating window
GLUE_MAX = 6         # characters allowed between the name and the figure
MAX_PRICE = 99999.0
MIN_PRICE = 1.0

# Channel branding that OCR merges into the line; it must go before matching or
# the name never lines up with the figure.
WATERMARK = re.compile(
    r"(?:真探唐仁杰|真探唐仁|唐仁杰|真深唐仁杰|哔哩哔哩|bilibili|bilib\w*|\b[A-Z]{2,}[-\s]?\d{2,4}\b)",
    re.I,
)
# Burned-in camera labels: PNS-160, VS-160, PPNS-160, KAILAS...
HARDWARE = re.compile(r"(?:\b[A-Z]{2,6}-?\d{2,4}\b|KAILAS|ANTA)", re.I)

NUMBER = re.compile(r"(?<![\d.*？?])(\d{1,6}(?:\.\d{1,2})?)(?![\d])")
MASKED = re.compile(r"[*＊？?]\s*\d|\d\s*[*＊？?]")

CURRENCY_AFTER = (
    (re.compile(r"^\s*[（(]?\s*(?:港币|港元|港纸|HKD)", re.I), "HKD", True),
    (re.compile(r"^\s*[（(]?\s*(?:澳门币|葡币|MOP)", re.I), "MOP", True),
    (re.compile(r"^\s*[（(]?\s*(?:人民币|RMB|CNY)", re.I), "CNY", True),
    (re.compile(r"^\s*[（(]?\s*(?:泰铢|THB)", re.I), "THB", True),
    (re.compile(r"^\s*[（(]?\s*(?:日元|日币|JPY)", re.I), "JPY", True),
    (re.compile(r"^\s*[（(]?\s*(?:美元|美金|USD)", re.I), "USD", True),
    (re.compile(r"^\s*[（(]?\s*(?:欧元|EUR)", re.I), "EUR", True),
    (re.compile(r"^\s*[（(]?\s*(?:韩元|KRW)", re.I), "KRW", True),
    (re.compile(r"^\s*[（(]?\s*(?:新台币|台币|TWD)", re.I), "TWD", True),
    (re.compile(r"^\s*[￥¥]"), "CNY", True),
    # 元/块 are how a Hong Kong blogger says HKD: 鸡翅尖30块 is thirty dollars, not
    # thirty yuan. Only a hard marker (￥, 人民币) overrides the video's currency.
    (re.compile(r"^\s*元"), "CNY", False),
    (re.compile(r"^\s*块(?:钱|半)?"), "CNY", False),
    (re.compile(r"^\s*[（(]?\s*\$"), "$", True),
)
# A figure followed by one of these is a count, a date or a clock, not money.
QUANTITY = re.compile(
    r"^\s*(?:种|款|道|例|份|个|只|条|位|人|桌|瓶|杯|碗|盘|串|片|块儿|年|月|日|号|天|小时|分钟|次|楼|克|斤|两|度|％|%)"
)
# Words that make the clause a bill rather than a dish price.
TOTAL = re.compile(
    r"(?:人均|一共|总共|合计|总计|买单|结账|这顿|这一顿|花了|消费|三个人|两个人|四人|三人|两人|"
    r"多少钱|贵不贵|划不划算)"
)
# Glue that may sit between the dish name and its figure: a variant suffix, a
# particle, a bracket. Anything else means the number belongs to another word.
SUFFIX = re.compile(r"^\s*(?:[（(][^）)]{0,6}[）)])?\s*(?:半份|一份|小份|大份|中份|半只|一只|小|大|中)?\s*[啊呀呢哦哈的了是就卖收，,、:：]?\s*")
# Words that name a food but cannot stand alone as a lookup key: trimming a name
# down to one of these would match half the video.
GENERIC_NOUN = ("鸡", "鸭", "鹅", "肉", "牛", "鱼", "虾", "蟹", "面", "饭", "粉",
                "菜", "汤", "饼", "包", "饺", "肠", "蛋", "粥", "糕", "茶")

# How the figure may be introduced before the name: 3块钱单点的辣汁.
LEAD = re.compile(r"^\s*(?:[（(][^）)]{0,6}[）)])?\s*[的]?\s*")


def clean(text):
    """Drop the burned-in branding, keep a single space where it was.

    The space matters. A subtitle line reads ``1 真探唐仁杰 3块钱单点的辣汁``:
    removing the watermark without a space glues the frame counter onto the price
    and turns 3 into 13. Keeping one space also stops ``NUMBER`` from reading
    across the removal, so a stray digit is read as its own (rejected) figure
    instead of merging into the next one.
    """
    text = WATERMARK.sub(" ", str(text or ""))
    text = HARDWARE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def default_currency(segments):
    """HKD when the video is set in Hong Kong, CNY otherwise.

    Cheaper and safer than plumbing the shop's city down here - the Hong Kong
    caches carry no ``city`` field at all. Three signals, any one is enough:

    * 香港 on the location card in the first ten seconds (``香港 澳洲牛奶公司``);
    * 香港 plus a 港币 quote anywhere (``我们两个人在香港`` + ``三个人港币887``);
    * two or more 港币 quotes on their own.

    A mainland video that says 香港 once in passing trips none of them. And when a
    dish carries its own hard marker (``126.9￥``) the marker wins: 爱文生 is in
    Hong Kong but quotes RMB-converted prices, and the hand-verified record keeps
    them as CNY.
    """
    money = city_early = city = 0
    for segment in segments or []:
        text = str(segment.get("text") or "")
        start = float(segment.get("start") or 0.0)
        money += len(re.findall(r"港币|港元|港纸|HKD", text, re.I))
        if "香港" in text:
            city += 1
            if start <= 10.0:
                city_early = 1
    if city_early or money >= 2 or (money and city):
        return "HKD"
    return "CNY"


def _value(raw):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not (MIN_PRICE <= value <= MAX_PRICE):
        return None
    # A four-digit integer with no decimal and no currency marker is a year or a
    # masked figure far more often than a price.
    if value >= 1900 and "." not in str(raw):
        return None
    return value


# Between a figure and the name only particles may sit; a noun there means the
# figure belongs to a different dish.
GLUE_ONLY = re.compile(r"[\s的了吗啊呀呢哦嘛，,、:：]{0,3}")


def _currency_in(text, currency):
    """The currency marker at the start of ``text``, if any."""
    for pattern, code, hard in CURRENCY_AFTER:
        if pattern.match(text):
            if code == "$":
                return currency
            if code == "CNY" and not hard:
                return currency or "CNY"
            return code
    return None


def _after(text, index, currency):
    """A figure that follows the name: 大杂54, 烧肉110（港币）."""
    tail = text[index:]
    match = SUFFIX.match(tail)
    if not match:
        return None
    rest = tail[match.end():]
    number = NUMBER.match(rest)
    if not number:
        return None
    if number.start() > GLUE_MAX:
        return None
    value = _value(number.group(1))
    if value is None:
        return None
    after = rest[number.end():]
    if QUANTITY.match(after):
        return None
    code = _currency_in(after, currency)
    if code:
        return value, code
    # No marker at all: only accept a tight adjacency (半份啊218), otherwise the
    # number is somebody else's.
    if number.start() <= 2:
        return value, ""
    return None


def _before(text, index, currency):
    """A figure that precedes the name: 3块钱单点的辣汁, 75芝士汉堡."""
    head = text[:index]
    number = None
    for match in NUMBER.finditer(head):
        number = match
    if number is None:
        return None
    value = _value(number.group(1))
    if value is None:
        return None
    between = head[number.end():]
    if len(between) > GLUE_MAX:
        return None
    if QUANTITY.match(between):
        return None
    code = _currency_in(between, currency)
    if not code:
        return None
    # Between the marker and the name there may be particles (3块钱单点的辣汁)
    # but not another noun: 18块猪排 毒蛇面道 is the pork chop's price, and the
    # name that follows it is the next dish.
    rest = between
    for pattern, _, _ in CURRENCY_AFTER:
        found = pattern.match(between)
        if found:
            rest = between[found.end():]
            break
    if rest and not (GLUE_ONLY.fullmatch(rest) or rest.endswith("的")):
        return None
    return value, code


def variants(name):
    """Ways the same dish can be written in a subtitle line, longest first.

    ``炸鱼皮`` is spoken as ``鱼皮23（港币）``: the cooking verb is dropped and the
    OCR subtitle carries only the noun. Trimming one leading character recovers
    those rows. Nothing shorter is tried - a two-character noun is the floor, and
    bare ``鸡``/``肉``/``面`` are refused because they occur in every other
    sentence of a food video.
    """
    key = clean(name)
    out = [key]
    if len(key) >= 3:
        shorter = key[1:]
        if len(shorter) >= 2 and shorter not in GENERIC_NOUN:
            out.append(shorter)
    return out


def candidates_for(name, text, currency):
    """Every (value, currency, position) this clause offers for ``name``."""
    body = clean(text)
    for key in variants(name):
        found = []
        start = body.find(key)
        while start != -1:
            end = start + len(key)
            after = _after(body, end, currency)
            if after:
                found.append((after[0], after[1], end))
            before = _before(body, start, currency)
            if before:
                found.append((before[0], before[1], start))
            start = body.find(key, start + 1)
        if found:
            return found
    return []


def spoken_price(name, segments, anchor=None, radius=RADIUS, within=None, currency=""):
    """The price this blogger said for this dish, or nothing.

    ``currency`` fills in for a bare ``$``; when empty it is inferred from the
    transcript (``default_currency``). An explicit figure always wins over the
    inference.
    """
    currency = currency or default_currency(segments)
    low = high = None
    if within:
        start, end = within
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
            low, high = float(start) - WITHIN_PAD, float(end) + WITHIN_PAD

    scored = []
    for segment in segments or []:
        start = float(segment.get("start") or 0.0)
        end = float(segment.get("end") or start)
        text = str(segment.get("text") or "")
        if not text or MASKED.search(text):
            continue
        if TOTAL.search(text):
            continue
        if anchor is not None and (end < anchor - radius or start > anchor + radius):
            continue
        if low is not None and (end < low or start > high):
            continue
        for value, code, _position in candidates_for(name, text, currency):
            distance = 0.0 if anchor is None else abs(((start + end) / 2) - anchor)
            scored.append((distance, start, value, code or currency, text))

    if not scored:
        return {"price": None, "currency": "", "text": "", "time": None, "status": "empty"}

    scored.sort(key=lambda row: (row[0], row[1]))
    best = scored[0]
    # Two different figures at the same distance is a coin flip, not a reading.
    rivals = {row[2] for row in scored if row[0] <= best[0] + 1.0}
    if len(rivals) > 1:
        return {"price": None, "currency": "", "text": best[4], "time": None, "status": "ambiguous"}
    return {"price": best[2], "currency": best[3] or currency, "text": best[4],
            "time": round(best[1], 2), "status": "ok"}


def apply(rows, segments, currency="", anchor_of=None):
    """Fill ``price`` on rows that have none. Never overwrites an existing one.

    Called after ``dish_pick.pick``, deliberately: a spoken price must not feed
    the scorer, or adding this channel would silently change which dishes are
    kept. It only completes rows that were already chosen.

    No eating-window clipping here, unlike the review channel: the price is said
    while *ordering*, which happens before the first bite - 荣记粉面 quotes
    大杂54 at 36 s and starts eating at 45 s. Name adjacency plus the bill-word
    filter is what keeps this honest.
    """
    filled = 0
    for row in rows or []:
        if row.get("price") is not None:
            continue
        anchor = anchor_of(row) if anchor_of else None
        found = spoken_price(row.get("name"), segments, anchor=anchor, currency=currency)
        row["spokenPriceStatus"] = found["status"]
        if found["status"] != "ok":
            continue
        row["price"] = found["price"]
        row["priceCurrency"] = found["currency"]
        row["priceEvidence"] = found["text"]
        row["priceSource"] = "spoken"
        row["priceTime"] = found["time"]
        filled += 1
    return filled
