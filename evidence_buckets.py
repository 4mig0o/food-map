"""Observe-only evidence routing: count where every visible line goes.

Step 1 of the dish-pipeline refactor. This module never edits a candidate, never
drops a candidate and never runs inside the production extractor: it reads the
finished result and reports which structural anchor (price / layout / visual /
introduced) each candidate actually holds. Its only job is to make the current
routing measurable before any rule changes, so later steps can be compared
against a frozen baseline.

Anchor meanings (deliberately conservative, see 视频菜品分析-架构诊断与重构方案.md):

  price       the candidate carries a per-dish amount
  layout      reserved for the table channel (dish_table.py, step 2); always
              false here so the baseline stays comparable
  visual      the frame that shows the name is a detail (non-person) frame:
              kind == detail-candidate and faceRatio < 0.02
  introduced  an explicit naming construction (这是/这个叫/这道是/招牌 …)

A candidate with none of these is what the review queue currently fills up with;
counted as ``narrativePoolSize`` and kept verbatim in ``narrative`` so the text is
archived, searchable and still visible to the independent recall audit.
"""

BUCKETS_VERSION = "buckets-1-observe-only"
ANCHORS = ("price", "layout", "visual", "introduced")
FACE_RATIO_LIMIT = 0.02
NAME_FRAME_TOLERANCE = 0.75
POOL_LIMIT = 240


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def name_frame(candidate):
    """The image entry recorded closest to the name evidence time.

    Entries that carry a ``kind`` were scored by LocalFrameScorer and are
    preferred: an unscored entry (a replay, or a pre-scoring extractor run)
    has no kind and no faceRatio, so it cannot support the visual anchor.
    """
    stamp = _number(candidate.get("nameEvidenceTime"))
    if stamp is None:
        return None
    best = None
    for item in candidate.get("imageCandidates") or []:
        moment = _number(item.get("time"))
        if moment is None:
            continue
        gap = abs(moment - stamp)
        if gap > NAME_FRAME_TOLERANCE:
            continue
        key = (0 if item.get("kind") is not None else 1, gap)
        if best is None or key < best[0]:
            best = (key, item)
    return best[1] if best else None


def anchors_of(candidate, stored=None):
    """Structural anchors for one candidate.

    ``stored`` is the matching candidate from the published result (matched on
    ``dedupKey``). Two fields cannot be answered from a replay alone:

    * the extractor sets ``image`` to the frame the name was seen in, so a
      replay always looks "illustrated" even when the curated presentation
      image was later dropped for being a person shot;
    * a replay skips frame scoring, so its ``imageCandidates`` carry no
      ``kind``/``faceRatio`` and the visual anchor would read absent for all.

    Both are therefore read from the published copy when one exists, and
    ``visualSource`` records which side answered.
    """
    stored = stored or {}
    price = candidate.get("price") is not None
    own = name_frame(candidate)
    borrowed = name_frame(stored)
    if (own or {}).get("kind") is not None:
        frame, visual_source = own, "own"
    elif borrowed is not None:
        frame, visual_source = borrowed, "stored"
    else:
        frame, visual_source = own, "none"
    face = _number((frame or {}).get("faceRatio"))
    visual = (frame or {}).get("kind") == "detail-candidate" and face is not None and face < FACE_RATIO_LIMIT
    introduced = candidate.get("nameBasis") == "introduced-label" or stored.get("nameBasis") == "introduced-label"
    return {"price": price, "layout": False, "visual": visual, "introduced": introduced,
            "visualSource": visual_source}


def normalise_reason(reason):
    """Collapse per-line human notes into one counter key.

    A reviewed overlay writes a unique sentence per retired line
    (``audit-reviewed-exclusion: 100.25秒广告/自带参茶段：…``). Keyed verbatim
    they turn a 181-video report into megabytes of one-count rows, so the
    prefix before the colon is the bucket.
    """
    text = str(reason or "").strip()
    if not text:
        return ""
    if text.startswith("audit-reviewed-exclusion"):
        return "audit-reviewed-exclusion"
    return text


def has_anchor(anchors):
    return any(anchors.get(key) for key in ANCHORS)


def anchor_combo(anchors):
    """'+'-joined anchor names, or 'none'.

    The combination matters more than any single anchor: it is what tells us
    whether an anchor is worth keeping in the gate.
    """
    return "+".join(key for key in ANCHORS if anchors.get(key)) or "none"


def narrative_entry(candidate, anchors=None, reason=""):
    current = anchors or anchors_of(candidate)
    return {
        "text": candidate.get("nameEvidence") or candidate.get("baseName") or candidate.get("name"),
        "name": candidate.get("baseName") or candidate.get("name"),
        "time": candidate.get("nameEvidenceTime", candidate.get("sourceTime")),
        "tier": candidate.get("reviewTier"),
        "source": candidate.get("evidenceSource"),
        "nameBasis": candidate.get("nameBasis"),
        "image": candidate.get("image") or "",
        "frameKind": (name_frame(candidate) or {}).get("kind"),
        "anchors": {key: current.get(key) for key in ANCHORS},
        "reason": reason or ("no-structural-anchor" if not has_anchor(current) else "kept-by-anchor"),
    }


def build(candidates, filtered=None, speech_clues=None, records=None, stored=None):
    """Summarise routing for one video without changing anything.

    ``illustrated`` means "has a picture the user would see". With a published
    index (``stored``) only the published copy answers it, because a replay
    candidate always carries the raw observation frame and would otherwise
    report 100% coverage for a queue that ships 28%.
    """
    candidates = list(candidates or [])
    filtered = list(filtered or [])
    records = list(records or [])
    stored = list(stored or [])
    by_key = {item.get("dedupKey"): item for item in stored if item.get("dedupKey")}

    record_sources = {"ocr": 0, "bilibili-subtitle": 0, "speech": 0, "other": 0}
    for row in records:
        source = str(row.get("source") or "")
        record_sources[source if source in record_sources else "other"] += 1

    anchors = {key: 0 for key in ANCHORS}
    anchors["none"] = 0
    visual_source = {"own": 0, "stored": 0, "none": 0}
    crosstab = {}
    clue_total = clue_unanchored = priced = illustrated = 0
    for candidate in candidates:
        current = anchors_of(candidate, by_key.get(candidate.get("dedupKey")))
        visual_source[current["visualSource"]] += 1
        crosstab.setdefault(str(candidate.get("reviewTier") or "?"), {}).setdefault(
            anchor_combo(current), 0)
        crosstab[str(candidate.get("reviewTier") or "?")][anchor_combo(current)] += 1
        if has_anchor(current):
            for key in ANCHORS:
                if current[key]:
                    anchors[key] += 1
        else:
            anchors["none"] += 1
        if candidate.get("reviewTier") == "clue":
            clue_total += 1
            if not has_anchor(current):
                clue_unanchored += 1
        if candidate.get("price") is not None:
            priced += 1
        # a replay always carries the raw observation frame; only the published
        # copy knows whether a curated presentation image survived
        witness = by_key.get(candidate.get("dedupKey")) if by_key else None
        if (witness or {}).get("image") or (candidate.get("image") if not by_key else False):
            illustrated += 1

    reasons = {}
    for row in filtered:
        reason = normalise_reason(row.get("reason"))
        if not reason:
            continue
        reasons[reason] = reasons.get(reason, 0) + 1
    menu_dropped = sum(count for reason, count in reasons.items() if "menu" in reason)
    signage_dropped = sum(count for reason, count in reasons.items() if "signage" in reason)

    pool = [narrative_entry(c, anchors_of(c, by_key.get(c.get("dedupKey"))))
            for c in candidates if not has_anchor(anchors_of(c, by_key.get(c.get("dedupKey"))))]
    return {
        "bucketsVersion": BUCKETS_VERSION,
        "records": record_sources,
        "outcomes": {
            "candidate": len(candidates) - clue_total,
            "clue": clue_total,
        },
        "anchors": {key: anchors[key] for key in ANCHORS + ("none",)},
        "visualSource": visual_source,
        "crosstab": crosstab,
        "clueWithoutAnyAnchor": clue_unanchored,
        "priced": priced,
        "illustrated": illustrated,
        "speechClues": len(speech_clues or []),
        "dropped": {
            "menu": menu_dropped,
            "signage": signage_dropped,
            "reasons": dict(sorted(reasons.items(), key=lambda pair: (-pair[1], pair[0]))),
        },
        "priceRows": 0,
        "narrativePoolSize": len(pool),
    }, pool[:POOL_LIMIT]
