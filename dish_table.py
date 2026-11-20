"""Pure-geometry price-table detection: boxes in, label/price rows out.

Step 2 of the dish-pipeline refactor. This module deliberately contains **no
dish vocabulary, no price blacklist and no OCR correction table**. It answers
one question:

    given the text boxes of a single frame, which cells form a price table,
    and which label cell sits next to which price cell?

Every lexical judgement (is this a dish? is this an aggregate bill? is this an
ad?) stays outside, so the geometry can be audited on its own and reused by any
later rule without dragging dish rules with it.

Three outputs, in increasing distance from the pixels:

  cells(lines, frame_height)      normalised boxes with centre/size
  detect_frame(lines, height)     one frame -> Table(rows=[Row(label, price)])
  aggregate(tables)               a window of frames -> slot rows with the
                                  OCR variants seen for each slot

``aggregate`` is the part that matters for the reported problem: a menu stays on
screen for ~2 s and the OCR reads a different subset of it in every frame. The
same physical row is therefore recovered by **row index inside the table**, not
by string similarity - a string metric would happily merge ``小锅`` with
``中锅`` (one character apart, different prices) while failing on ``小锅`` vs
``小自`` (also one character apart, same row). Geometry has no such ambiguity as
long as the frame shows the whole table.
"""

import re

CELL_MIN_HEIGHT = 0.012      # fraction of frame height; below this it is a speck
CELL_MAX_HEIGHT = 0.150      # above this it is a title or a merged paragraph
CELL_MIN_ASPECT = 0.45       # w/h below this is a vertical sliver (a single 达)
CELL_MAX_WIDTH = 0.85        # fraction of frame width; above this it is a banner
LABEL_OFFSET = 0.45          # a label sits this many heights above its price
SKIP_PENALTY = 1.20          # cost of leaving a cell unpaired, in heights
LABEL_MIN_GAP = -0.50        # allow the boxes to overlap by half a height
LABEL_MAX_GAP = 14.0         # beyond this a label belongs to some other column
COLUMN_X_TOLERANCE = 2.0     # price column spread limit, in median heights
WINDOW_GAP_SECONDS = 2.0     # frames further apart than this are different menus
MIN_ROWS = 2
STRONG_ROWS = 3              # a 3-row table is more than two numbers that happen to align
MIN_FRAMES = 2               # a 2-row table therefore has to persist across frames
MERGE_PRICE_RATIO = 5.0      # a cell holding "40 20" reads as 4020: five times the menu
MERGE_MIN_ROWS = 3           # below this a median says nothing about the menu

PRICE_RE = re.compile(
    r"^(?:[¥￥]\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:块钱|元|块)?"
    r"(?:\s*[/／]?\s*(?:只|份|斤|例|位|碗|条|串|个))?$"
)
INLINE_RE = re.compile(
    r"^(?P<label>[^\d]{1,14}?)(?:[¥￥]?\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*"
    r"(?:块钱|元|块)?(?:\s*[/／]?\s*(?:只|份|斤|例|位|碗|条|串|个))?)$"
)
PUNCTUATION = re.compile(r"^[\s:：·.,，。!！?？\-—_/／|()（）\[\]【】]+$")


def frame_width(frame_height):
    """The OCR frame is scaled to 810x1440 on a 1080x1920 video; width follows."""
    return round(frame_height * 0.5625) if frame_height else 0


def _box(line):
    points = line.get("box") or []
    if len(points) < 4:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def cell(line, frame_height):
    """One text box, normalised. Returns None when the box cannot be a table cell."""
    box = _box(line)
    text = str(line.get("text") or "").strip()
    if not box or not text or PUNCTUATION.match(text):
        return None
    x0, y0, x1, y1 = box
    height, width = y1 - y0, x1 - x0
    if height <= 0 or width <= 0:
        return None
    if not CELL_MIN_HEIGHT * frame_height <= height <= CELL_MAX_HEIGHT * frame_height:
        return None
    if width < CELL_MIN_ASPECT * height:
        return None
    if frame_width(frame_height) and width > CELL_MAX_WIDTH * frame_width(frame_height):
        return None
    return {"text": text, "box": [x0, y0, x1, y1], "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2,
            "h": height, "w": width, "score": float(line.get("score") or 0),
            "time": line.get("time"), "image": line.get("image") or ""}


def price_of(text):
    """The amount in a price cell, or None. Bare 4-digit numbers count (menus
    drop the 元); longer digit runs are phone numbers and order ids."""
    match = PRICE_RE.match(str(text or "").strip())
    return float(match.group(1).replace(",", ".")) if match else None


def inline_split(text):
    """``小锅10元`` -> (``小锅``, 10.0). Returns (None, None) when not applicable."""
    match = INLINE_RE.match(str(text or "").strip())
    if not match:
        return None, None
    label = match.group("label").strip()
    if not label or PUNCTUATION.match(label):
        return None, None
    return label, float(match.group("price").replace(",", "."))


def cells(lines, height):
    out = []
    for line in lines or []:
        item = cell(line, height)
        if item:
            out.append(item)
    return out


def _pairing_cost(label, price):
    """Cost of reading ``label`` as the name of ``price``, or None if impossible.

    A menu column keeps its order: labels run top to bottom exactly like the
    prices beside them, and a label sits slightly above its own price (the OCR
    box is tighter than the printed cell). That is the whole model - it needs no
    vocabulary and it survives a missing row, which nearest-neighbour cannot:
    when the OCR drops the leftmost label, nearest-neighbour shifts every label
    up by one row and pairs 中锅 with 78元.
    """
    height = max(label["h"], price["h"])
    gap = price["box"][0] - label["box"][2]
    if not LABEL_MIN_GAP * price["h"] <= gap <= LABEL_MAX_GAP * price["h"]:
        return None
    offset = price["cy"] - label["cy"]
    if not -0.2 * height <= offset <= 1.8 * height:
        return None
    return abs(offset - LABEL_OFFSET * height) + 0.02 * abs(gap)


def _match(labels, prices):
    """Monotone (order-preserving) assignment of labels to prices with skips."""
    if not labels or not prices:
        return []
    heights = sorted(item["h"] for item in labels + prices)
    height = heights[len(heights) // 2]
    skip = SKIP_PENALTY * height
    empty = float("inf")
    cost = [[empty] * (len(prices) + 1) for _ in range(len(labels) + 1)]
    step = [[None] * (len(prices) + 1) for _ in range(len(labels) + 1)]
    cost[0][0] = 0.0
    for i in range(len(labels) + 1):
        for j in range(len(prices) + 1):
            here = cost[i][j]
            if here == empty:
                continue
            if i < len(labels) and here + skip < cost[i + 1][j]:
                cost[i + 1][j], step[i + 1][j] = here + skip, "skip-label"
            if j < len(prices) and here + skip < cost[i][j + 1]:
                cost[i][j + 1], step[i][j + 1] = here + skip, "skip-price"
            if i < len(labels) and j < len(prices):
                pair = _pairing_cost(labels[i], prices[j])
                if pair is not None:
                    # tie-break: when a label is missing, "pair from row 0" and
                    # "pair from row 1" cost exactly the same. Prefer the later
                    # rows, because the cell a camera clip or a hand covers is the
                    # top one - so the orphan is the top price, not the bottom one.
                    pair += 1e-4 * (len(prices) - 1 - j)
                if pair is not None and here + pair < cost[i + 1][j + 1]:
                    cost[i + 1][j + 1], step[i + 1][j + 1] = here + pair, "pair"
    pairs, i, j = [], len(labels), len(prices)
    while i or j:
        move = step[i][j]
        if move == "pair":
            pairs.append((labels[i - 1], prices[j - 1]))
            i, j = i - 1, j - 1
        elif move == "skip-label":
            i -= 1
        elif move == "skip-price":
            j -= 1
        else:
            break
    return pairs


def detect_frame(lines, height, time=None, image=None):
    """One frame -> Table, or None when the geometry does not support a table."""
    items = cells(lines, height)
    if not items:
        return None
    rows, labels, prices = [], [], []
    for item in items:
        label, amount = inline_split(item["text"])
        if label and amount is not None and price_of(item["text"]) is None:
            # the cell already holds its own price: a one-cell row
            rows.append({"label": label, "labelBox": item["box"], "price": amount,
                         "priceBox": item["box"], "score": item["score"], "inline": True})
        elif price_of(item["text"]) is not None:
            prices.append(item)
        elif not label:
            labels.append(item)
    labels.sort(key=lambda entry: entry["cy"])
    prices.sort(key=lambda entry: entry["cy"])
    for label, price in _match(labels, prices):
        rows.append({"label": label["text"], "labelBox": label["box"],
                     "price": price_of(price["text"]),
                     "priceBox": price["box"], "inline": False,
                     "score": min(label["score"], price["score"])})
    if len(rows) < MIN_ROWS:
        return None
    lefts = sorted(row["priceBox"][0] for row in rows)
    median_h = sorted(item["h"] for item in items)[len(items) // 2]
    # the price column must stay put, but OCR boxes of the same column differ in
    # width by ~one character, so the allowance grows with the row count
    if max(lefts) - min(lefts) > COLUMN_X_TOLERANCE * median_h * len(rows):
        return None
    rows.sort(key=lambda row: row["priceBox"][1])
    return {"time": time if time is not None else (lines or [{}])[0].get("time"),
            "image": image or (lines or [{}])[0].get("image") or "",
            "rows": rows, "rowCount": len(rows)}


def extract(records, height):
    """Group timed records by frame and detect one table per frame."""
    frames = {}
    for record in records or []:
        key = (record.get("time"), record.get("image"))
        frames.setdefault(key, []).append(record)
    tables = []
    for (time, image), lines in sorted(frames.items(), key=lambda pair: (pair[0][0] or 0)):
        table = detect_frame(lines, height, time=time, image=image)
        if table:
            tables.append(table)
    return tables


def windows(tables, gap=WINDOW_GAP_SECONDS):
    """Split tables into windows: a menu that leaves the screen and comes back
    later is a different menu, and row indices are only comparable inside one."""
    ordered = sorted(tables, key=lambda table: table["time"] or 0)
    out, current = [], []
    for table in ordered:
        if current and (table["time"] or 0) - (current[-1]["time"] or 0) > gap:
            out.append(current)
            current = []
        current.append(table)
    if current:
        out.append(current)
    return out


def merged_price_rows(rows):
    """Rows whose amount is two adjacent price columns read as one number.

    A two-price menu (``40 / 20`` for large and small) sits so close that OCR
    returns a single cell ``4020``. The cell is not wrong about the digits, it
    is wrong about how many numbers it contains, and no lexical rule can tell
    ``4020`` from a real 4020-yuan dish.

    The ratio test is what makes it geometric: inside one table the prices live
    in a narrow band, so a value five times the reference is a merge, not a
    dish. The reference is the **lower quartile**, not the median: when half the
    rows of a short table are merges (``[35, 40, 4020, 4020]``) the median is
    itself a merged value and nothing gets dropped.
    """
    prices = sorted(row["price"] for row in rows if row["price"] is not None)
    if len(prices) < MERGE_MIN_ROWS:
        return []
    reference = prices[len(prices) // 4]
    if not reference:
        return []
    return [row for row in rows
            if row["price"] is not None and row["price"] > MERGE_PRICE_RATIO * reference]


def mature(rows, frames):
    """Is this more than two numbers that happen to line up?

    Measured on the corpus: every one of the 35 noise windows found by the
    first cut was a single frame holding two symbol-labelled amounts read off
    one bill. Requiring three rows *or* two frames removes all of them while
    keeping 89% of the real menu rows.
    """
    return len(rows) >= STRONG_ROWS or frames >= MIN_FRAMES


def aggregate(tables, gap=WINDOW_GAP_SECONDS):
    """Window of frames -> slot rows, each carrying every reading seen.

    Only frames that show the whole table take part in slotting: a frame where
    OCR caught one row cannot say which slot that row belongs to, so it is kept
    as evidence but never allowed to shift the indices.
    """
    out = []
    for group in windows(tables, gap):
        full = max((table["rowCount"] for table in group), default=0)
        if full < MIN_ROWS:
            continue
        slots = [{"slot": index, "readings": []} for index in range(full)]
        for table in group:
            if table["rowCount"] != full:
                continue
            ordered = sorted(table["rows"], key=lambda row: row["priceBox"][1])
            for index, row in enumerate(ordered):
                slots[index]["readings"].append({
                    "label": row["label"], "price": row["price"], "score": row["score"],
                    "time": table["time"], "image": table["image"],
                    "labelBox": row["labelBox"], "priceBox": row["priceBox"],
                    "inline": row["inline"],
                })
        rows = []
        for slot in slots:
            readings = slot["readings"]
            if not readings:
                continue
            labels, prices = {}, {}
            for reading in readings:
                labels[reading["label"]] = labels.get(reading["label"], 0) + 1
                prices[reading["price"]] = prices.get(reading["price"], 0) + 1
            best = max(readings, key=lambda reading: (reading["score"], -abs(reading["price"])))
            # vote by count first, then by accumulated OCR score: a value read once
            # at 0.98 beats a value read twice at 0.55 only when the counts tie
            def strongest(votes, readings_of):
                return max(votes, key=lambda value: (votes[value], readings_of(value)))
            label = strongest(labels, lambda value: sum(r["score"] for r in readings
                                                       if r["label"] == value))
            top_price = strongest(prices, lambda value: sum(r["score"] for r in readings
                                                            if r["price"] == value))
            rows.append({
                "slot": slot["slot"],
                "label": label,
                "labelVariants": dict(sorted(labels.items(), key=lambda pair: -pair[1])),
                "price": top_price,
                "priceVariants": dict(sorted(prices.items(), key=lambda pair: pair[0])),
                "priceStatus": "ok" if len(prices) == 1 else "conflict",
                "score": round(sum(reading["score"] for reading in readings) / len(readings), 3),
                "frames": len(readings),
                "firstTime": min(reading["time"] for reading in readings),
                "lastTime": max(reading["time"] for reading in readings),
                "image": best["image"],
                "labelBox": best["labelBox"],
                "priceBox": best["priceBox"],
                "linkStatus": "unlinked",
            })
        if len(rows) < MIN_ROWS:
            continue
        merged = merged_price_rows(rows)
        if merged:
            merged_rows = {id(row) for row in merged}
            rows = [row for row in rows if id(row) not in merged_rows]
        if not mature(rows, len(group)):
            continue
        out.append({
            "firstTime": group[0]["time"], "lastTime": group[-1]["time"],
            "frames": len(group), "fullFrames": sum(1 for t in group if t["rowCount"] == full),
            "rows": rows,
            "droppedMerged": [{"label": row["label"], "price": row["price"]} for row in merged],
        })
    return out


def price_rows(groups):
    """Flatten aggregated windows into the ``priceRows`` contract of the plan."""
    out = []
    for group in groups:
        table_id = "t-%.1f-%d" % (group["firstTime"] or 0, len(group["rows"]))
        for row in group["rows"]:
            out.append({
                "tableId": table_id,
                "slot": row["slot"],
                "label": row["label"],
                "labelVariants": row["labelVariants"],
                "price": row["price"],
                "priceVariants": row["priceVariants"],
                "priceStatus": row["priceStatus"],
                "priceUnit": "元",
                "time": row["firstTime"],
                "timeRange": [row["firstTime"], row["lastTime"]],
                "frames": row["frames"],
                "frameKey": row["image"],
                "labelBox": row["labelBox"],
                "priceBox": row["priceBox"],
                "score": row["score"],
                "linkStatus": "unlinked",
                "pendingParent": None,
            })
    return out
