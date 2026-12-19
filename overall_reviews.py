"""Independent overall-review source; reads never promote transcription candidates."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from store_review import summarize

STATUSES = {"pending", "needs-verification", "verified", "no-summary", "missing-media"}
# original-media: 逐句听辨原音频／视频后发布；text-transcript: 逐行对照 B 站烧录字幕
# 后发布（未听辨）。两者都必须有 checkedRanges 与逐句 reviewed，差别只在证据强度，
# 由界面明示“已听辨／据字幕”，不允许把字幕核对标成听辨。
VERIFICATION_METHODS = {"original-media", "text-transcript"}
LOCK = threading.RLock()
VIDEO_ID = re.compile(r"BV[A-Za-z0-9]{10}\Z")


class ReviewError(ValueError):
    def __init__(self, status, message, field=None):
        self.status = status
        self.fields = {}
        if status == 400:
            if field is None:
                lower = message.lower()
                field = ("expectedVersion" if "expectedversion" in lower else
                         "verification" if "confirmation" in lower or "verification" in lower or "media unavailable" in lower else
                         "checkedRanges" if "checked range" in lower else
                         "segments" if any(word in lower for word in ("sentence", "segment", "evidence")) else "status")
            label = {"expectedVersion": "版本", "verification": "原始音视频核验", "checkedRanges": "已核对时间范围", "segments": "评价片段", "status": "评价状态"}.get(field.split("[")[0], "评价字段")
            message = f"{label}无效，请检查后重试（{message}）"
            self.fields[field] = message
        elif status == 404:
            message = "店铺不存在或原始音视频不可用"
        elif status == 409:
            message = "评价已被修改或正在保存，请刷新后重试"
        super().__init__(message)


def source_path(root):
    return Path(root) / "data" / "store-overall-reviews.json"


# store-overall-reviews.json 有 11.9MB，解析一次约 1 秒。地图页每次刷新都要
# 读它（/data/restaurants.json 会 decorate 150 家店），不缓存的话抽屉打开会被
# 拖到 20s 以上，界面验证用例成片超时（§9ai）。
# 缓存键是 (路径, mtime_ns, size)：写盘走 write_lock + os.replace 原子替换，
# mtime 必然变化，所以不需要额外的失效通知。
_SOURCE_CACHE = {}
_SOURCE_CACHE_LOCK = threading.Lock()


def _read_source_file(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schemaVersion") != 1 or not isinstance(data.get("records"), dict):
        raise ReviewError(500, "Invalid overall-review source envelope")
    return data


def load_source(root, *, readonly=False):
    """readonly=True 时返回缓存里的同一份对象，调用方必须只读不写。

    decorate_restaurants 只读（它对每条 record 自己 deepcopy），省掉整份 11.9MB
    的拷贝；save_review 会改返回的 dict 再写盘，必须走默认的副本语义。
    """
    path = source_path(root)
    if not path.exists():
        return {"schemaVersion": 1, "records": {}}
    try:
        stat = path.stat()
    except OSError:
        return {"schemaVersion": 1, "records": {}}
    key = (str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _SOURCE_CACHE_LOCK:
        cached = _SOURCE_CACHE.get("entry")
        if cached and cached[0] == key:
            # 调用方（save_review）会直接改返回的 dict 再写盘，必须给副本，
            # 否则未提交的修改会留在缓存里被后续请求读到。
            return cached[1] if readonly else copy.deepcopy(cached[1])
        data = _read_source_file(path)
        _SOURCE_CACHE["entry"] = (key, data)
        return data if readonly else copy.deepcopy(data)


def find_store(root, video_id):
    if not VIDEO_ID.fullmatch(video_id):
        raise ReviewError(404, "Store not found")
    rows = json.loads((Path(root) / "data" / "restaurants.json").read_text(encoding="utf-8-sig"))
    store = next((row for row in rows if row.get("sourceVideoId") == video_id), None)
    if store is None:
        raise ReviewError(404, "Store not found")
    return store


def media_path(root, video_id, kind):
    if not VIDEO_ID.fullmatch(video_id) or kind not in {"audio", "video"}:
        raise ReviewError(404, "Media not found")
    base = Path(root).resolve()
    path = base / "analysis-work" / video_id / ("audio.wav" if kind == "audio" else "video.m4s")
    if not path.resolve().is_relative_to(base):
        raise ReviewError(404, "Media not found")
    return path


def materials(root, video_id):
    prefix = f"/api/restaurants/{video_id}/overall-review/media/"
    return {"audio": prefix + "audio", "video": prefix + "video",
            "available": {kind: media_path(root, video_id, kind).is_file() for kind in ("audio", "video")}}


def default_record(root, video_id):
    available = materials(root, video_id)["available"]
    return {"version": 0, "status": "pending" if any(available.values()) else "missing-media",
            "segments": [], "checkedRanges": [], "verification": {"method": "", "confirmed": False}}


def interval(value, label, field=None):
    if not isinstance(value, dict):
        raise ReviewError(400, label + " must be an object", field)
    start, end = value.get("startTime"), value.get("endTime")
    if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) for n in (start, end)) or not 0 <= start < end:
        raise ReviewError(400, label + " requires finite 0 <= startTime < endTime", field)
    return start, end


def file_revision(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size, info.st_ino
    except FileNotFoundError:
        return None


@lru_cache(maxsize=4096)
def indexed_duration(path, revision):
    if revision is None:
        return None
    return (json.loads(path.read_text(encoding="utf-8-sig")).get("media") or {}).get("duration")


def validate_record(root, video_id, body, source=None):
    # source：调用方已经加载好的整份记录。decorate_restaurants 要校验 90 多家店，
    # 不传的话每次校验都会重读并解析 11.9MB 的 store-overall-reviews.json，
    # 单次 /data/restaurants.json 实测被拖到 10 秒（§9ai）。
    if not isinstance(body, dict) or body.get("status") not in STATUSES:
        raise ReviewError(400, "Invalid overall-review status")
    status = body["status"]
    if source is None:
        source = load_source(root)
    existing = source["records"].get(video_id, {})
    duration = (existing.get("preparation") or {}).get("duration")
    if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
        duration = None
        for result_path in (Path(root) / "analysis-work" / video_id / "result.json", Path(root) / "analysis-results" / f"{video_id}.json"):
            try:
                candidate = indexed_duration(result_path, file_revision(result_path))
                if isinstance(candidate, (int, float)) and not isinstance(candidate, bool) and math.isfinite(candidate) and candidate > 0:
                    duration = candidate
                    break
            except (OSError, ValueError, TypeError, AttributeError):
                pass
    def timed(value, label, field):
        span = interval(value, label, field)
        if duration is not None and span[1] > duration:
            raise ReviewError(400, label + " exceeds known media duration", field)
        return span
    segments, ranges, verification = body.get("segments", []), body.get("checkedRanges", []), body.get("verification", {})
    if not isinstance(segments, list) or not isinstance(ranges, list) or not isinstance(verification, dict):
        raise ReviewError(400, "segments/checkedRanges must be arrays; verification must be an object")
    if "confirmed" in verification and not isinstance(verification["confirmed"], bool):
        raise ReviewError(400, "verification.confirmed must be boolean")
    checked = []
    for range_index, item in enumerate(ranges):
        range_field = f"checkedRanges[{range_index}]"
        span = timed(item, "checked range", range_field)
        if item.get("sourceVideoId") != video_id:
            raise ReviewError(400, "Cross-video checked range", range_field + ".sourceVideoId")
        checked.append(span)
    # Adjacent checked ranges can jointly cover a sentence.
    coverage = []
    for start, end in sorted(checked):
        if coverage and start <= coverage[-1][1]:
            coverage[-1] = (coverage[-1][0], max(end, coverage[-1][1]))
        else:
            coverage.append((start, end))
    sentences_count = 0
    for segment_index, segment in enumerate(segments):
        segment_field = f"segments[{segment_index}]"
        start, end = timed(segment, "segment", segment_field)
        if "sourceVideoId" in segment and segment["sourceVideoId"] != video_id:
            raise ReviewError(400, "Cross-video segment", segment_field + ".sourceVideoId")
        sentences = segment.get("sentences")
        if not isinstance(sentences, list) or not sentences:
            raise ReviewError(400, "Each segment needs sentences", segment_field + ".sentences")
        for sentence_index, sentence in enumerate(sentences):
            sentence_field = f"{segment_field}.sentences[{sentence_index}]"
            lo, hi = timed(sentence, "sentence", sentence_field)
            if not start <= lo < hi <= end:
                raise ReviewError(400, "Sentence outside segment", sentence_field)
            if not isinstance(sentence.get("text"), str) or not sentence["text"].strip():
                raise ReviewError(400, "Sentence text required", sentence_field + ".text")
            evidence = sentence.get("evidence")
            if not isinstance(evidence, dict) or evidence.get("sourceVideoId") != video_id:
                raise ReviewError(400, "Sentence requires same-video evidence.sourceVideoId", sentence_field + ".evidence.sourceVideoId")
            if "reviewed" in sentence and not isinstance(sentence["reviewed"], bool):
                raise ReviewError(400, "Sentence reviewed must be boolean", sentence_field + ".reviewed")
            if status == "verified" and (sentence.get("reviewed") is not True or not any(a <= lo < hi <= b for a, b in coverage)):
                raise ReviewError(400, "Verified sentences require reviewed=true and checked-range coverage", sentence_field)
            sentences_count += 1
    if status in {"verified", "no-summary"}:
        method = verification.get("method")
        if method not in VERIFICATION_METHODS or verification.get("confirmed") is not True or not checked:
            raise ReviewError(400, "Explicit verification confirmation and checkedRanges required")
        if method == "original-media" and not any(materials(root, video_id)["available"].values()):
            raise ReviewError(400, "Original media unavailable")
    if status == "verified" and not sentences_count:
        raise ReviewError(400, "Verified review needs sentences")
    if status == "no-summary" and segments:
        raise ReviewError(400, "no-summary must have no segments")
    return copy.deepcopy({"status": status, "segments": segments, "checkedRanges": ranges, "verification": verification})


_SUBTITLE_WATERMARK = re.compile(
    r"(?:[bsl][il]{1,3}[bB][il]{0,3}[bB]?[il]{0,3}"          # bilibili 台标 OCR 的各种变体
    r"|bi+li+bli+\w*|bi+bli+\w*|si+bli+\w*|li+bli+\w*"
    r"|bilbl[iy]+|bilibi+l?|biibili|silbili+|ilibl+|bilbli)", re.I)
_SUBTITLE_LEAD = re.compile(r"^[\s#竹山出|·•\-—*]+")
_SUBTITLE_KEEP = re.compile(r"[\u4e00-\u9fff0-9A-Za-z]")
_SUBTITLE_CACHE = {}


def _subtitle_text(value):
    text = _SUBTITLE_WATERMARK.sub(" ", str(value or ""))
    text = re.sub(r"\s+", " ", text)
    return _SUBTITLE_LEAD.sub("", text).strip()


def subtitle_stream(root, video_id, limit=900):
    """Read-only, deduplicated burned-in subtitle lines for text review.

    烧录字幕会随说话逐帧变长（同一句被识别成多行），这里按前缀包含关系合并，
    只留最终成形的一行；台标、水印碎片丢弃。结果按文件 mtime 缓存。
    """
    path = Path(root) / "analysis-results" / f"{video_id}.json"
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return []
    if key in _SUBTITLE_CACHE:
        return copy.deepcopy(_SUBTITLE_CACHE[key])
    try:
        analysis = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    rows = subtitle_lines((analysis.get("ocr") or {}).get("items") or [], limit=limit)
    _SUBTITLE_CACHE[key] = copy.deepcopy(rows)
    return rows


def subtitle_lines(ocr_items, limit=900):
    """Same cleaning as :func:`subtitle_stream`, but on in-memory OCR items.

    Production builds the dish list before the cache file exists, so it cannot
    go through ``subtitle_stream``. The two paths must agree exactly - the
    picking threshold was calibrated on these lines - hence one implementation
    with the file read left to the caller.
    """
    frames = []
    for item in ocr_items or []:
        moment = item.get("time")
        if not isinstance(moment, (int, float)) or isinstance(moment, bool):
            continue
        lines = " ".join(str(line.get("text", "")) for line in (item.get("subtitleLines") or []))
        text = _subtitle_text(lines or item.get("text", ""))
        if len(_SUBTITLE_KEEP.findall(text)) < 2:
            continue
        frames.append((float(moment), text))
    frames.sort()
    # 频道台标常以「台标+空格+正话」烧在每行开头（“真探唐仁 这但凡”），OCR 还会写错字，
    # 所以按“首词前两字”找高频台标：占行数三成以上、且首词 3–6 字时才剥，避免误删正常语句。
    lead = {}
    for _, text in frames:
        token = text.split(" ", 1)[0]
        if len(token) >= 2:
            lead[token[:2]] = lead.get(token[:2], 0) + 1
    frequent = max(lead, key=lead.get) if lead else ""
    if frequent and lead[frequent] >= max(10, len(frames) * 0.3):
        cleaned = []
        for moment, text in frames:
            head, _, rest = text.partition(" ")
            if rest and head.startswith(frequent) and 3 <= len(head) <= 6:
                text = rest.strip()
            if len(_SUBTITLE_KEEP.findall(text)) >= 2:
                cleaned.append((moment, text))
        frames = cleaned
    # 剩下的整段固定前缀（例如台标只占一行）再按 3–8 字前缀兜一次。
    heads = {}
    for _, text in frames:
        for length in range(3, min(8, len(text)) + 1):
            head = text[:length]
            heads[head] = heads.get(head, 0) + 1
    threshold = max(6, int(len(frames) * 0.08))
    marks = sorted((head for head, count in heads.items() if count >= threshold), key=len, reverse=True)
    # 长前缀已经覆盖的短前缀不重复处理（“真探唐仁杰”命中时不再单独剥“真探唐”）。
    marks = [mark for mark in marks if not any(mark != other and other.startswith(mark) for other in marks)]
    if marks:
        cleaned = []
        for moment, text in frames:
            stripped = text
            for mark in marks:
                if stripped.startswith(mark):
                    stripped = stripped[len(mark):].strip()
                    break
            if len(_SUBTITLE_KEEP.findall(stripped)) >= 2:
                cleaned.append((moment, stripped))
        frames = cleaned
    merged, current = [], None
    for moment, text in frames:
        if current is None:
            current = [moment, moment, text]
            continue
        previous = "".join(_SUBTITLE_KEEP.findall(current[2]))
        fresh = "".join(_SUBTITLE_KEEP.findall(text))
        if fresh == previous or fresh.startswith(previous) or previous in fresh:
            current[2], current[1] = text, moment
        elif fresh in previous:
            current[1] = moment
        else:
            merged.append(current)
            current = [moment, moment, text]
    if current:
        merged.append(current)
    rows = [{"startTime": start, "endTime": end, "text": text}
            for start, end, text in merged if len(_SUBTITLE_KEEP.findall(text)) >= 2][:limit]
    return rows


def get_review(root, video_id):
    store = find_store(root, video_id)
    record = copy.deepcopy(load_source(root)["records"].get(video_id, default_record(root, video_id)))
    analysis_path = Path(root) / "analysis-results" / f"{video_id}.json"
    if analysis_path.is_file():
        from overall_review_sources import select_source
        selection = select_source(json.loads(analysis_path.read_text(encoding="utf-8-sig")), video_id)
        record["sourceSelection"] = {key: selection[key] for key in ("kind", "source", "reason", "language")}
        if selection["kind"] != "subtitle":
            safe, quarantined = [], []
            for candidate in record.get("candidates", []):
                origins = [s.get("evidenceSource", "") for s in candidate.get("sentences", [])]
                (quarantined if any("#/subtitle/cues" in origin for origin in origins) else safe).append(candidate)
            if quarantined:
                record["candidates"] = safe
                record["quarantinedTranslatedCandidates"] = quarantined
    return {"record": record, "version": record["version"], "materials": materials(root, video_id),
            "subtitles": subtitle_stream(root, video_id),
            "legacyReview": store.get("legacyReview", store.get("review", ""))}


@contextmanager
def write_lock(root):
    # OS-owned advisory lock releases automatically on process exit/crash.
    path = source_path(root).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with LOCK, path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + 5
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ReviewError(409, "Overall-review source locked; retry")
                time.sleep(0.02)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def save_review(root, video_id, body):
    find_store(root, video_id)
    expected = body.get("expectedVersion") if isinstance(body, dict) else None
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise ReviewError(400, "expectedVersion must be a nonnegative integer")
    record = validate_record(root, video_id, body)
    with write_lock(root):
        source = load_source(root)
        current = source["records"].get(video_id, {"version": 0})["version"]
        if expected != current:
            raise ReviewError(409, "Overall review changed; refresh before saving")
        record.update(version=current + 1, updatedAt=datetime.now(timezone.utc).isoformat())
        # Only review fields are client-editable; keep candidates and provenance.
        source["records"][video_id] = {**source["records"].get(video_id, {}), **record}
        path = source_path(root)
        fd, name = tempfile.mkstemp(prefix=".overall-review-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(source, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            if path.exists():
                backup_dir = path.parent / "overall-review-backups"
                backup_dir.mkdir(exist_ok=True)
                shutil.copy2(path, backup_dir / f"{time.time_ns()}.json")
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    return get_review(root, video_id)


def reading_key(segment):
    """An edited or retimed quotation must immediately supersede its reading copy."""
    fields = [(s.get("sourceVideoId"), s["startTime"], s["endTime"], s["text"],
               s.get("rawText"), s.get("evidenceSource")) for s in segment["sentences"]]
    material = [segment["startTime"], segment["endTime"], fields]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=2)
def _read_readings(path, mtime_ns, size, inode):
    return json.loads(path.read_text("utf8"))["readings"]


def review_readings(root):
    path = Path(root) / "data/store-overall-review-readings.json"
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {}
    return _read_readings(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


def segment_reading(segment, editions):
    entry = editions.get(reading_key(segment))
    if entry:
        return entry["text"]
    # Only use the current timed text when there is no matching editorial copy.
    parts = [s["text"].strip() for s in segment["sentences"] if s["text"].strip()]
    if not parts:
        return ""
    text = parts[0]
    for part in parts[1:]:
        if (text[-1] not in "，。；！？：、…,.!?;:“‘「（(" and part[0] not in "，。；！？：、…,.!?;:）)」”’"
                and not text.endswith(("我觉得", "因为", "但是", "一个", "就是", "特别", "非常"))):
            text += "，"
        text += part
    return text if text[-1] in "。！？…!?.」”’）)" else text + "。"


def decorate_restaurants(root, rows, *, preserve_legacy=False):
    # readonly：这里只读 source，每条 record 自己 deepcopy 后再改。
    source_doc = load_source(root, readonly=True)
    source = source_doc["records"]
    editions = review_readings(root)
    output = []
    for raw in rows:
        row = copy.deepcopy(raw)
        video_id = row.get("sourceVideoId", "")
        if not VIDEO_ID.fullmatch(video_id):
            row["review"] = ""
            output.append(row)
            continue
        record = copy.deepcopy(source[video_id]) if video_id in source else default_record(root, video_id)
        # Even hand-edited source cannot publish unless it passes the same guard.
        if record.get("status") in {"verified", "no-summary"}:
            try:
                validate_record(root, video_id, record, source=source_doc)
            except ReviewError:
                record["status"] = "needs-verification"
        if record.get("status") != "verified":
            record["segments"] = []
        for segment in record["segments"]:
            segment["displayText"] = segment_reading(segment, editions.get(video_id, {}))
        row["overallReview"] = {key: record[key] for key in ("version", "status", "segments", "checkedRanges", "verification", "updatedAt") if key in record}
        row["overallReviewStatus"] = record["status"]
        if record.get("status") != "verified":
            # 未核验也要有一段能读的话，否则地图上 116 家只剩一句「暂无」。草稿单独
            # 放在 reviewDraft，不动 status、不动 review：候选永远不会变成引语。
            draft = summarize(record)
            if draft:
                row["reviewDraft"] = draft
        if not preserve_legacy:
            row["legacyReview"] = row.get("legacyReview", row.get("review", ""))
            row["review"] = "\n".join(sentence["text"] for segment in record["segments"] for sentence in segment["sentences"])
        output.append(row)
    return output


def stream_media(handler, root, video_id, kind):
    find_store(root, video_id)
    path = media_path(root, video_id, kind)
    if not path.is_file():
        raise ReviewError(404, "Media unavailable")
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        start, end = 0, size - 1
        requested = handler.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested.strip())
            valid = bool(match and any(match.groups()) and size)
            if valid:
                left, right = match.groups()
                if left:
                    start = int(left)
                    end = min(int(right), size - 1) if right else size - 1
                    valid = start < size and start <= end
                else:
                    suffix = int(right)
                    start = max(0, size - suffix)
                    valid = suffix > 0
            if not valid:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Accept-Ranges", "bytes")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
        handler.send_response(206 if requested else 200)
        handler.send_header("Content-Type", "audio/wav" if kind == "audio" else "video/mp4")
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(max(0, end - start + 1)))
        if requested:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        handler.end_headers()
        stream.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            block = stream.read(min(64 * 1024, remaining))
            if not block:
                break
            handler.wfile.write(block)
            remaining -= len(block)
