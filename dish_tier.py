"""Structural tiering: does this line have the identity of a dish, or only look like one?

Step 3 of the refactor. Step 1 measured what the current rule does; step 2 built
the table channel. This module is the decision itself, in four buckets:

    candidate      (S1 price | S2 layout)  and  S3 picture
    structure-only the first half without a picture nearby  -> unlinked price rows
    narrative      neither S1 nor S2                        -> archive only
    unresolved     no frame was ever scored                 -> keep the current tier

Why a conjunction: on the published queue of 2 170 rows, ``visual`` alone is
98.5% filler, ``price`` alone 86.7%, but ``price + visual`` is **1.2%**. A
burned-in caption sits on a food frame whether or not the text is a dish name,
so the picture can only corroborate something else.

Why the picture is read over the whole episode
----------------------------------------------
The obvious definition - "is the frame the text appeared on a faceless detail
shot" - demotes real dishes whose caption happened to sit over a reaction shot.
``麻酱烧饼19块钱`` is the smallest example: the caption frame is a person shot,
0.5 s later there are two faceless detail frames of the shaobing. Judged on its
own frame it is demoted; judged over ±2 s it is kept. Measured on the published
queue, moving from own-frame to episode keeps 17 more real candidates and costs
nothing.

Three-valued picture
--------------------
``picture`` is ``True`` / ``False`` / ``None``. ``None`` means *nobody scored the
frames*, which is not the same as "there is no dish picture": an offline replay,
and any extraction that runs before frame scoring, both land here. Collapsing
``None`` to ``False`` would demote 80% of the corpus for a reason that does not
exist, so the current tier is kept and the row is counted as ``unresolved``.
That count is exactly the work the real flip has to do by scoring frames
*before* extraction.

Why S4 is reported but not decisive
-----------------------------------
The plan counted "introduced aloud" (``这是/这个叫/招牌 + 名称``) as a structural
anchor. Measured on the published queue, the 34 rows whose only anchor is S4
contain **zero** real dishes: 19 are narration fragments that happen to start
with 这个/这是 (``工作``, ``腰花``, ``到的差不多``, ``可圈可点``), 14 have no picture
and the single row the old rule accepted (``一家福建菜``) is not a dish name.
So S4 stays in the anchor dictionary - it is informative, and a better detector
may rescue it - but ``DECISIVE`` is S1 and S2 only.

Usage:
    from dish_tier import classify
    bucket, anchors = classify(candidate, windows, stored)
"""

BUCKETS = ("candidate", "structure-only", "narrative", "unresolved")
TIERS_VERSION = "tier-3-four-buckets"
ANCHORS = ("price", "layout", "visual", "introduced")
# S4 is measured, reported and deliberately NOT decisive - see the note below.
DECISIVE = ("price", "layout")
# The queue UI has two shelves ("菜品候选" / "待核线索"). A name with a price or a
# table slot belongs on the first one even without a picture: it is a dish the
# video vouches for structurally, it just cannot be auto-selected.
BUCKET_TIER = {"candidate": "candidate", "structure-only": "candidate", "narrative": "clue"}
MAX_NAME_LENGTH = 16     # mirror of the extractor's sanity guard; longer is a sentence
FACE_RATIO_LIMIT = 0.02
PICTURE_RADIUS = 2.0     # seconds; the episode, not the single caption frame
TABLE_TOLERANCE = 1.0    # a table row may precede the caption that names it
LABEL_MIN_LENGTH = 2


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def picture(candidate, stored=None, frames_scored=False):
    """True / False / None - is there a faceless close-up of the dish nearby?

    ``faceRatio`` of 0 is a real reading (a frame with no face at all), so it
    must never be read through ``or`` - that turns 0 into "missing".

    ``frames_scored`` separates two very different ``None``s. Without it, a menu
    row whose frames were all dropped by the presentation filter is "unknown";
    with it, "this video's frames were classified and none of this row's is a
    dish close-up" is a real ``False``. 达达炒鸡's 小锅/中锅/大锅 are that case.
    """
    for source in (candidate, stored or {}):
        # A selected main image is already a verified dish close-up:
        # ``dish_quality.apply_quality`` only fills it from a ``detail-candidate``
        # frame with ``faceRatio == 0`` inside the episode. Re-deriving it from
        # the ±2 s window demoted 261 priced rows whose picture sits later in the
        # same episode - 削面 12, 扇贝 95, 大刀牛肉 45 - which is a bug in the
        # radius, not a property of the dish.
        if source.get("image"):
            return True
        stamp = _number(source.get("nameEvidenceTime"))
        if stamp is None:
            continue
        scored = [item for item in source.get("imageCandidates") or []
                  if item.get("kind") is not None
                  and abs((_number(item.get("time")) or 0) - stamp) <= PICTURE_RADIUS]
        if not scored:
            continue
        return any(item.get("kind") == "detail-candidate"
                   and (_number(item.get("faceRatio")) is not None)
                   and _number(item.get("faceRatio")) < FACE_RATIO_LIMIT
                   for item in scored)
    return False if frames_scored else None


def _same_label(label, candidate):
    """Does a table cell label name this candidate?

    Both directions are needed: the table says ``香辣花甲`` and so does the
    candidate; the table says ``中锅`` and the candidate is ``炒鸡（中锅）``.
    """
    text = str(label or "").strip()
    name = str(candidate.get("baseName") or candidate.get("name") or "").strip()
    variant = str(candidate.get("variant") or "").strip()
    if len(text) < LABEL_MIN_LENGTH or not name:
        return False
    if text == name or (variant and text == variant):
        return True
    return text in name or name in text


def layout_anchor(candidate, windows):
    """Is this name one of the label cells of a table that is on screen now?"""
    stamp = _number(candidate.get("nameEvidenceTime"))
    if stamp is None or not windows:
        return False
    for window in windows:
        first, last = window.get("firstTime"), window.get("lastTime")
        if first is None or last is None:
            continue
        if not first - TABLE_TOLERANCE <= stamp <= last + TABLE_TOLERANCE:
            continue
        if any(_same_label(row.get("label"), candidate) for row in window.get("rows") or []):
            return True
    return False


def anchors(candidate, windows=None, stored=None, frames_scored=False):
    """The four structural anchors, with ``visual`` allowed to be unknown."""
    return {
        "price": candidate.get("price") is not None,
        "layout": layout_anchor(candidate, windows),
        "visual": picture(candidate, stored, frames_scored),
        "introduced": candidate.get("nameBasis") == "introduced-label"
                      or (stored or {}).get("nameBasis") == "introduced-label",
    }


def classify(candidate, windows=None, stored=None, frames_scored=False):
    """-> (bucket, anchors)."""
    items = anchors(candidate, windows, stored, frames_scored)
    structural = any(items[key] for key in DECISIVE)
    if not structural:
        return "narrative", items
    if len(str(candidate.get("baseName") or candidate.get("name") or "")) > MAX_NAME_LENGTH:
        # A 17-character "name" is a caption sentence, not a label; the length
        # guard predates this module and is kept so the flip cannot resurrect
        # rows the extractor already refused.
        return "narrative", items
    if items["visual"] is None:
        return "unresolved", items
    return ("candidate" if items["visual"] else "structure-only"), items


def settle(candidate, windows=None, stored=None, frames_scored=False):
    """Write the bucket onto the row, in place. -> (bucket, anchors).

    ``tierBucket`` is the four-way answer; ``reviewTier`` stays the two-value
    field the queue UI and ``autoSelectable`` already speak, so the flip does
    not need a coordinated frontend release. ``unresolved`` deliberately leaves
    ``reviewTier`` alone: it means "no frames were scored", not "demoted".
    """
    bucket, marks = classify(candidate, windows, stored, frames_scored)
    candidate["structureAnchors"] = {key: marks[key] for key in ANCHORS}
    candidate["tierBucket"] = bucket
    candidate["tiersVersion"] = TIERS_VERSION
    if bucket == "unresolved":
        candidate.setdefault("reviewTier", "clue")
        return bucket, marks
    candidate["reviewTier"] = BUCKET_TIER[bucket]
    candidate["autoSelectable"] = bucket == "candidate"
    candidate["reviewReasons"] = {
        "candidate": [],
        "structure-only": ["structural-anchor-without-picture"],
        "narrative": ["no-structural-anchor"],
    }[bucket]
    return bucket, marks


def kept(candidate, windows=None, stored=None, frames_scored=False):
    """Would this row still reach a person?"""
    bucket, _ = classify(candidate, windows, stored, frames_scored)
    return bucket in ("candidate", "unresolved")


def summarize(items):
    return "+".join(key for key in ANCHORS if items.get(key)) or "none"
