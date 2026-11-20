"""Classify evidence before dish extraction; keep every exclusion inspectable."""
import math
import re


def geometry(record):
    box = record.get("box") or []
    if len(box) != 4:
        return None
    width = math.dist(box[0], box[1])
    height = math.dist(box[1], box[2])
    angle = math.degrees(math.atan2(box[1][1] - box[0][1], box[1][0] - box[0][0]))
    return width, height, angle


CONTEXT_RULES_VERSION = "menu-columns-5-decimal-label-boundary"
DIRECT_COMPARISON = re.compile(r"(?<!性价)比(?!较|如|例)")
COMPARISON = re.compile(r"想起|想起来|类似|相比|比起|跟.{0,12}(?:一样|相比)|像(?=.{0,12}(?:面|粉|肉|鱼|汤|饭|饼|菜))|(?:以前|上次|别家|那家|别处).{0,12}(?:吃|做|卖)|" + DIRECT_COMPARISON.pattern)
INTRO = re.compile(r"^(?:接下来|下一道|再来|我们点|今天点|点的是|上来的是|这道叫|这道是|这个叫|这是)")
RETURN = re.compile(r"^(?:这个就|这碗就|这盘就|但这|但是这|我们这|咱们这)")


def requires_context_refresh(data):
    """Invalidate actual old false-positive decisions, not every completed scan."""
    if not isinstance(data, dict):
        return False

    def false_trigger(text):
        return isinstance(text, str) and "性价比" in text and COMPARISON.search(text) is None

    audit = data.get("candidateAudit") or {}
    decisions = (audit.get("decisions") or []) if isinstance(audit, dict) else []
    for row in [*(data.get("filteredMentions") or []), *decisions]:
        if isinstance(row, dict) and "comparison" in str(row.get("reason", "")) and false_trigger(row.get("text")):
            return True
    for candidate in data.get("dishCandidates") or []:
        if not isinstance(candidate, dict):
            continue
        for evidence in candidate.get("contextEvidence") or []:
            if isinstance(evidence, dict) and false_trigger(evidence.get("text")):
                return True
    return False


def menu_column_members(frame):
    """Grow aligned menu labels from a repeated price column, never whole frames."""
    horizontal = []
    for row in frame:
        g = geometry(row)
        if g and abs(g[2]) <= 40 and g[0] >= g[1] and g[1] > 0:
            horizontal.append((row, row['box'][0][0], row['box'][0][1], g[1], g[2]))
    prices = [r for r in horizontal if re.fullmatch(r'\d+(?:\.\d+)?\s*(?:元|块)(?:.*)', str(r[0].get('text', '')))]
    members = set()
    for seed in prices:
        angle = math.radians(seed[4])
        def project(r):
            return (r[0], r[1]*math.cos(angle)+r[2]*math.sin(angle),
                    -r[1]*math.sin(angle)+r[2]*math.cos(angle), r[3])
        aligned = [project(r) for r in horizontal if abs(r[4]-seed[4]) <= 15]
        _, x, y, h = project(seed)
        price_ids = {id(r[0]) for r in prices}
        column = [r for r in aligned if id(r[0]) in price_ids and abs(r[1] - x) <= h * 1.5
                  and abs(r[2]-y) <= h*10 and .65 <= r[3] / h <= 1.5]
        # Repeated observations on one row are not a multi-row menu.
        levels = []
        for r in sorted(column, key=lambda r: r[2]):
            if not levels or r[2] - levels[-1] >= h * .65:
                levels.append(r[2])
        if len(levels) < 3 or max(levels) - min(levels) > h * 20:
            continue
        members.update(id(r[0]) for r in column)
        labels = [r for r in aligned if .65 <= r[3] / h <= 1.5
                  and h * 1.5 < abs(x - r[1]) <= h * 12
                  and any(abs(r[2] - p[2]) <= h * 1.2 for p in column)]
        frontier = list(labels)
        seen = {id(r[0]) for r in frontier}
        while frontier:
            current = frontier.pop()
            for r in aligned:
                if (id(r[0]) not in seen and .65 <= r[3] / h <= 1.5
                        and abs(r[1] - current[1]) <= h * 1.5
                        and h * .65 <= abs(r[2] - current[2]) <= h * 10):
                    seen.add(id(r[0]))
                    frontier.append(r)
        members.update(seen)
    return members


def contradicted_subtitle_comparison(row, trigger, records):
    """A malformed CC comparison cannot override repeated same-time screen text.

    Only a bare 比 followed by a predicate without a comparison object is checked.
    Valid objects, split comparisons, absent OCR and OCR-confirmed 比 keep existing
    conservative handling. Nothing here rewrites a dish name or the source text.
    """
    if row.get('source') != 'bilibili-subtitle' or not trigger or trigger.group() != '比':
        return []
    tail = str(row.get('text', ''))[trigger.end():].strip(' ，,。！？!?')
    if not re.fullmatch(r'(?:多|少|大|小|贵|便宜|好|快|慢)(?:了|些|一点|一些|得多)?', tail):
        return []
    groups = {}
    for screen in records:
        if (screen.get('source') != 'ocr' or screen.get('evidenceRole', 'caption') != 'caption'
                or not screen.get('image') or not isinstance(screen.get('time'), (int, float))
                or abs(screen['time'] - row['time']) > .8
                or not isinstance(screen.get('score'), (int, float)) or screen['score'] < .85):
            continue
        text = re.sub(r'\s+', '', str(screen.get('text', ''))).strip(' ，,。！？!?')
        if len(text) >= 3 and text.endswith(tail) and COMPARISON.search(text) is None:
            groups.setdefault(text, []).append(screen)
    for group in groups.values():
        if len({r['image'] for r in group}) >= 2 and len({r['time'] for r in group}) >= 2:
            return [{'text': r['text'], 'time': r['time'], 'image': r['image'], 'source': 'ocr'}
                    for r in sorted(group, key=lambda r: abs(r['time']-row['time']))[:4]]
    return []


def classify(records):
    rows = [dict(r) for r in records]
    frames = {}
    for row in rows:
        if row.get("source") == "ocr":
            frames.setdefault(row.get("image"), []).append(row)
    for frame in frames.values():
        menu_members = menu_column_members(frame)
        verticals = [r for r in frame if geometry(r) and geometry(r)[1] > geometry(r)[0] * 2.2 and re.search(r"\d|元|块", str(r.get("text", "")))]
        for row in frame:
            g = geometry(row)
            row["evidenceRole"] = "caption"
            if not g:
                continue
            width, height, angle = g
            # Bounding-box height is not character height for vertical menu columns.
            vertical = height > width * 2.2
            text = str(row.get("text", ""))
            neighbours = [other for other in frame if other is not row and geometry(other)
                          and abs(min(p[0] for p in other["box"]) - min(p[0] for p in row["box"])) < max(width, 150)
                          and abs(min(p[1] for p in other["box"]) - min(p[1] for p in row["box"])) < max(height * 3, 180)]
            quoted = bool(re.search(r"\d|元|块", text))
            small = bool(row.get("frameHeight")) and height < max(20, float(row["frameHeight"]) * .03)
            near_menu = any(min(p[1] for p in r["box"]) - 60 <= min(p[1] for p in row["box"]) <= max(p[1] for p in r["box"]) + 180 for r in verticals)
            if id(row) in menu_members:
                row.update(evidenceRole="menu", contextReason="menu-aligned-price-and-label-columns")
            elif near_menu and (vertical or len(neighbours) >= 2):
                row.update(evidenceRole="menu", contextReason="menu-region-layout")
            elif vertical and (quoted or len(neighbours) >= 2):
                row.update(evidenceRole="menu", contextReason="vertical-menu-column")
            elif small and quoted and any(re.search(r"\d|元|块", str(n.get("text", ""))) for n in neighbours):
                row.update(evidenceRole="menu", contextReason="menu-price-layout")
            elif abs(angle) > 15 or small or vertical:
                row.update(evidenceRole="unknown", contextReason="uncertain-background-text")
            if re.search(r"订餐|电话|营业时间|欢迎光临|地址|米其林", text):
                row.update(evidenceRole="signage", contextReason="signage-not-order")

    timeline = sorted([r for r in rows if r.get("source") in {"ocr", "bilibili-subtitle"}
                       and r.get("evidenceRole", "caption") == "caption" and isinstance(r.get("time"), (int, float))], key=lambda r: r["time"])
    active = None
    in_comparison = False
    targets = set()
    for row in timeline:
        text = str(row.get("text", ""))
        stamp = row["time"]
        row["mentionRole"] = "current"
        trigger = COMPARISON.search(text)
        conflicting_screen = contradicted_subtitle_comparison(row, trigger, timeline)
        if conflicting_screen:
            row.update(mentionRole='uncertain', contextReason='subtitle-comparison-conflict',
                       contextTriggerStatus='contradicted-by-repeated-screen-text', contextEvidence=conflicting_screen)
            # Isolate this subtitle's uncertainty; do not create a 30-second window.
            continue
        label = re.fullmatch(r"(?P<name>[\u4e00-\u9fff]{2,48}?)(?:也是|售价|卖|是)?(?:[0-9一二两三四五六七八九十]+(?:个|只|碗|份|串|条))?(?P<price>\d+(?:\.\d+)?(?:块[0-9一二三四五六七八九])?|[零〇一二两三四五六七八九十百千]+块[一二三四五六七八九])(?:毛|块钱|元|块)?(?:一只|一个|一份|/中例|/小例|/大例)?", text)
        independent_label = row.get("source") == "ocr" and label
        if independent_label and not trigger and not any(label['name'] in target or target in label['name'] for target in targets):
            active, targets = None, set()
            in_comparison = False
        if INTRO.search(text) and not trigger:
            active, targets = None, set()
            in_comparison = False
        if RETURN.search(text):
            in_comparison = False
        if trigger:
            active = row
            in_comparison = True
            # Only names after the relation are comparison objects; preserve the subject.
            tail = text[trigger.end():].strip(" 的，,。")
            tail = re.sub(r"^(?:什么|那个|那家|以前吃的|在.{1,6}吃的)", "", tail)
            if tail:
                targets.add(tail)
            row.update(mentionRole="comparison", contextReason="comparison-reference", contextEvidence=[{"text": text, "time": stamp}])
        elif active and stamp - active["time"] <= 30:
            same_target = any(text in target or target in text for target in targets if len(text) >= 2)
            if same_target:
                row.update(mentionRole="comparison", contextReason="comparison-continuation", contextEvidence=[{"text": active["text"], "time": active["time"]}])
            elif in_comparison and not RETURN.search(text):
                row.update(mentionRole="uncertain", contextReason="possible-comparison", contextEvidence=[{"text": active["text"], "time": active["time"]}])
    # Keep the current subject in "A比B..." while excluding the comparison tail.
    subjects = []
    for row in rows:
        if row.get("mentionRole") != "comparison":
            continue
        text = str(row.get("text", ""))
        match = DIRECT_COMPARISON.search(text)
        if match and match.start() >= 2:
            subject = text[:match.start()].strip(" ，,。")
            subjects.append({**row, "text": subject, "originalText": text, "mentionRole": "current", "contextReason": "", "contextEvidence": [{"text": text, "time": row["time"]}]})
    return rows + subjects
