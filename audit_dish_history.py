"""Read-only historical dish audit. No application imports, network or restore actions."""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOCAL = timezone(timedelta(hours=8))
SOURCES = ("restaurants", "confirmed-restaurants", "dish-review-history",
           "dish-review-progress", "review-progress")


def digest(obj, compact=True):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":") if compact else None).encode()).hexdigest()


def iso(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=LOCAL)
    return stamp.astimezone(LOCAL).isoformat(timespec="microseconds")


def stamp(path):
    found = re.search(r"(\d{8}-\d{6})(?:-(\d{6}))?", path.name)
    if not found:
        return ""
    return iso(datetime.strptime(found[1] + (found[2] or "000000"),
                                 "%Y%m%d-%H%M%S%f").isoformat())


def inputs(data):
    for key in SOURCES:
        if key != "review-progress":
            yield key, data / (key + ".json")
        for file in sorted((data / "backups").glob(key + "-*.json")):
            yield key + "-backup", file
        for file in sorted(data.glob(key + ".json.bak-*")):
            yield key + "-extra", file
    for file in sorted((data / "review-samples").glob("*.json")):
        yield "sample", file


def manifest(data):
    return {p.relative_to(data).as_posix(): [p.stat().st_size, p.stat().st_mtime_ns]
            for _, p in inputs(data)}


def collect(data):
    """Collapse unchanged runs per source and BV. Keep first/last references for each."""
    start = manifest(data)
    files, issues, states = {}, [], {}
    events = defaultdict(list)
    current, mirrors, progress, samples = {}, {}, {}, {}
    last, histories, revisions = {}, set(), defaultdict(set)
    counts = Counter()

    def issue(msg):
        issues.append([file, msg])

    def add(bv, dishes, at, kind, ref):
        if not bv or not isinstance(dishes, list) or not all(isinstance(x, dict) for x in dishes):
            issue(f"门店或菜品格式异常 {bv}")
            return
        if kind.endswith("-backup"):
            prior = last.get((bv, kind))
            if prior and states[prior["hash"]] == dishes:
                prior.update(last=ref, until=at, copies=prior["copies"] + 1)
                return
        key = digest(dishes)
        states.setdefault(key, dishes)
        event = dict(at=at, source=kind, ref=ref, hash=key, copies=1)
        if kind.endswith("-backup"):
            last[bv, kind] = event
        events[bv].append(event)
        return key

    for i, (kind, path) in enumerate(inputs(data)):
        file = path.relative_to(data).as_posix()
        if i % 500 == 0:
            print(i, file, flush=True)
        try:
            raw = path.read_bytes()
            files[file] = hashlib.sha256(raw).hexdigest()
            rows = json.loads(raw)
            when = stamp(path)
            if kind == "sample":
                row = rows["restaurant"]
                bv = row["sourceVideoId"]
                revision = digest(rows, compact=False)
                if path.stem != bv + "-" + revision[:16]:
                    issue("快照文件名与内容摘要不符")
                key = add(bv, row["dishes"], iso(rows["at"]), kind, file)
                samples[path.stem] = dict(hash=key, version=digest(row), revision=revision)
            elif kind.startswith(("review-progress", "dish-review-progress")):
                for bv, row in rows.items():
                    if kind == "dish-review-progress":
                        progress[bv] = row
                    revisions[bv].add(row.get("revision"))
            elif kind.startswith("dish-review-history"):
                # History entries are PRE-save contents. Timestamp is a boundary, not a commit.
                for bv, log in rows.items():
                    if kind == "dish-review-history":
                        counts["historyEntries"] += len(log)
                        counts["historyStores"] += 1
                    for index, item in enumerate(log):
                        token = (bv, item["at"])
                        # Compare full content even when two entries share the same timestamp.
                        prior = last.get(token)
                        if prior is not None and states[prior] == item["dishes"]:
                            continue
                        at = iso(item["at"])
                        key = add(bv, item["dishes"], at, "history" if kind == "dish-review-history"
                                  else "archived-history", f"{file}#/{bv}/{index}")
                        if token in histories:
                            issue(f"{bv} 同一历史时间存在不同内容 {at}")
                        histories.add(token)
                        last[token] = key
            else:
                seen = set()
                for id_, row in (rows.items() if isinstance(rows, dict) else
                                 ((x.get("sourceVideoId"), x) for x in rows)):
                    bv = row.get("sourceVideoId", id_)
                    if not bv or bv != id_ or bv in seen:
                        issue(f"重复、缺失或不匹配的 BV {id_} {bv}")
                        continue
                    seen.add(bv)
                    key = add(bv, row.get("dishes", []), when, kind, file)
                    if kind == "restaurants":
                        current[bv] = dict(name=row["name"], hash=key, version=digest(row))
                    elif kind == "confirmed-restaurants":
                        mirrors[bv] = key
            counts[kind] += 1
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            issue(str(exc))
    if start != manifest(data):
        raise RuntimeError("审计期间输入发生变化，请在资料稳定后重跑")
    return dict(manifest=start, files=files, issues=issues, events=events, states=states,
                current=current, mirrors=mirrors, progress=progress, samples=samples,
                progressVersions={k: len(v) for k, v in revisions.items()}, counts=counts)


def output(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def locations(root, out):
    root, out = root.resolve(), out.resolve()
    if root == out or root in out.parents:
        raise ValueError("报告目录不得位于源项目内")
    out.mkdir(exist_ok=True, parents=True)
    return root / "data", out


GROUPS = {
    "价格": ("price", "priceCurrency", "priceStatus", "priceReviewConfirmed"),
    "规格": ("quantity", "quantityUnit", "priceUnit"),
    "主图": ("image", "imageTime"),
    "附图": ("images",),
    "证据": ("sourceTime", "evidence", "priceEvidence", "priceTime", "priceObservations",
           "priceBasis", "priceCurrencyEvidence", "nameSource"),
    "核对": ("verificationStatus",),
    "描述": ("description",),
}
HIGH, CHECK, ORDINARY, UNKNOWN = "高可信疑似误改", "差异待判断", "未见异常或常规变更", "材料不足"


def identity(dish):
    return (str(dish.get("name") or "").strip(), str(dish.get("variant") or "").strip())


def photos(dish):
    return {p for p in [dish.get("image"), *(dish.get("images") or [])] if isinstance(p, str) and p}


def photo_status(root, value):
    path = (root / value).resolve()
    if root.resolve() not in path.parents:
        return "外部或越界引用"
    return "存在" if path.is_file() else "缺文件"


def changes(old, new):
    """Exact names and variants only. Do not infer deletion from an ambiguous pairing."""
    def index(rows):
        out = defaultdict(list)
        for i, dish in enumerate(rows):
            out[identity(dish)].append(i)
        return out
    a, b = index(old), index(new)
    for key in sorted(a.keys() | b.keys()):
        left, right = a[key], b[key]
        if len(left) > 1 or len(right) > 1 or not key[0]:
            if [old[i] for i in left] != [new[i] for i in right]:
                yield key, left, right, "同名多项或标识不全", []
        elif not left:
            yield key, [], right, "新增", []
        elif not right:
            possible = [i for i, v in enumerate(new) if identity(v)[0] == key[0]]
            shared = [i for i, v in enumerate(new) if photos(v) & photos(old[left[0]]) or
                      (v.get("sourceTime") is not None and
                       v.get("sourceTime") == old[left[0]].get("sourceTime"))]
            tag = "规格消失或合并疑点" if possible else "改名或合并疑点" if shared else "旧菜名未匹配"
            yield key, left, possible or shared, tag, []
        else:
            prev, curr = old[left[0]], new[right[0]]
            for group, fields in GROUPS.items():
                delta = [f for f in fields if prev.get(f) != curr.get(f)]
                if not delta:
                    continue
                if group == "附图" and not (photos(prev) - photos(curr)):
                    if set(prev.get("images") or []) == set(curr.get("images") or []):
                        continue
                yield key, left, right, group, delta


def assess(tag, fields, prev, curr, direct):
    if tag == "新增":
        return ORDINARY, "只在后一个版本中出现"
    if tag == "同名多项或标识不全":
        return UNKNOWN, "同名同规格记录无法唯一配对"
    if not fields:
        return CHECK, "未见明确删除日志，需核对改名、移除或合并意图"
    x, y = prev[0], curr[0]
    if tag == "附图" and photos(x) - photos(y):
        if (direct and x.get("verificationStatus") == y.get("verificationStatus") == "verified"
                and x.get("image") == y.get("image") and x.get("image")
                and x.get("images") and not y.get("images")
                and all(x.get(f) == y.get(f) for f in ("price", "description", "sourceTime", "evidence"))):
            return HIGH, "人工来源中已核实的附图全部消失，主图、价格、描述及原证据相同"
        return CHECK, "历史图片不再关联，需确认是否主动替换"
    if tag == "价格" and x.get("priceStatus") == "not_mentioned" and y.get("price") is not None:
        return CHECK, "未提及转为有报价，核验币种及报价依据"
    if tag == "核对" and x.get("verificationStatus") == "needs-review" and y.get("verificationStatus") == "verified":
        return ORDINARY, "待核转已核，仍保留字段变动记录"
    if tag == "描述" and y.get("description"):
        return ORDINARY, "描述更新"
    if all(x.get(f) in (None, "", [], False) and y.get(f) not in (None, "", []) for f in fields):
        return ORDINARY, "补充原空字段或补齐默认值"
    return CHECK, "请对照原始资料核实改动，旧值不一定更准确"


def analyze(data, raw):
    states = raw["states"]
    result, details, transitions = [], [], []
    for bv, store in sorted(raw["current"].items()):
        now = states[store["hash"]]
        events = raw["events"][bv]
        past = [e for e in events if e["at"]]
        past.sort(key=lambda e: e["at"])
        log = [e for e in past if e["source"] in ("history", "archived-history")]
        sample = [e for e in past if e["source"] == "sample"]
        backups = [e for e in past if e["source"].startswith("restaurants-")]
        mirror = [e for e in past if e["source"].startswith("confirmed-")]
        # Mirrors supply additional evidence but are not independent save operations.
        chain = [e for e in past if not e["source"].startswith("confirmed-")] + [next(e for e in events if e["source"] == "restaurants")]
        for first, second in zip(chain, chain[1:]):
            if first["hash"] == second["hash"]:
                continue
            items = list(changes(states[first["hash"]], states[second["hash"]]))
            transitions.append(dict(bv=bv, before=first, after=second, changes=items))
        flags = []
        if raw["mirrors"].get(bv) != store["hash"]:
            flags.append("当前人工镜像与正式菜品不一致")
        pr = raw["progress"].get(bv, {})
        completed = pr.get("state") == "completed"
        pending = [x.get("name") for x in now if x.get("verificationStatus") != "verified"]
        if completed and pending:
            flags.append("已完成仍有待核菜品 " + "、".join(pending))
        snapshot = raw["samples"].get(bv + "-" + str(pr.get("snapshot")))
        if completed and (not snapshot or snapshot["revision"] != pr.get("revision")):
            flags.append("完成快照缺失或摘要不符")
        version_changed = bool(completed and snapshot and snapshot["version"] != pr.get("dishVersion"))
        seen, findings = set(), []
        # Latest differing observation per dish and category. Keep full intermediate trace separately.
        direct = {e["hash"] for e in log + sample}
        verified = Counter(identity(x) for x in now if x.get("verificationStatus") == "verified")
        for event in sorted(past, key=lambda e: e.get("until", e["at"]), reverse=True):
            old = states[event["hash"]]
            for key, left, right, tag, fields in changes(old, now):
                if (key, tag) in seen:
                    continue
                seen.add((key, tag))
                prev, curr = [old[i] for i in left], [now[i] for i in right]
                grade, reason = assess(tag, fields, prev, curr, event["hash"] in direct)
                lost = set().union(*map(photos, prev)) - set().union(*map(photos, curr))
                missing = {v: photo_status(data.parent, v) for v in sorted(lost)}
                if grade == HIGH and any(v != "存在" for v in missing.values()):
                    grade, reason = CHECK, reason + "，原图未全部找到"
                if grade == HIGH:
                    reason += "，原图文件仍在，建议人工比对后仅恢复缺失关联"
                priority = ""
                if tag == "价格" and prev[0].get("priceStatus") == "not_mentioned" and curr[0].get("price") is not None:
                    priority = "未提及转报价，当前无确认标志" if not curr[0].get("priceReviewConfirmed") else "未提及转报价，已有确认标志"
                elif tag == "规格消失或合并疑点":
                    priority = "同名规格变化"
                elif tag == "旧菜名未匹配" and prev[0].get("verificationStatus") == "needs-review":
                    retained = Counter(identity(x) for x in old if x.get("verificationStatus") == "verified")
                    if retained and retained == verified and not pending:
                        priority = "已核名单不变、待核项消失"
                elif grade == HIGH:
                    priority = "附图疑似清空"
                findings.append(dict(priority=priority, directSource=event["hash"] in direct, bv=bv, store=store["name"], dish=key[0], variant=key[1],
                                     category=tag, confidence=grade, reason=reason, fields=fields,
                                     at=event.get("until", event["at"]), ref=event.get("last", event["ref"]),
                                     oldHash=event["hash"], newHash=store["hash"], oldRows=left,
                                     newRows=right, historicalPhotos=missing))
        details.extend(findings)
        grades = Counter(x["confidence"] for x in findings)
        verdict = (HIGH if grades[HIGH] else CHECK if grades[CHECK] or flags else
                   UNKNOWN if not past or grades[UNKNOWN] else ORDINARY)
        result.append(dict(bv=bv, name=store["name"], dishes=len(now), history=len(log),
                           samples=len(sample), formalBackups=sum(e["copies"] for e in backups),
                           mirrorBackups=sum(e["copies"] for e in mirror), completed=completed,
                           progressVersionDrift=version_changed, snapshotDishDrift=bool(completed and snapshot and snapshot["hash"] != store["hash"]),
                           flags=flags, verdict=verdict, counts=dict(grades),
                           first=past[0]["at"] if past else "", last=max(
                               (e.get("until", e["at"]) for e in past), default="")))
    return dict(stores=result, differences=details, transitions=transitions,
                outsideCurrent=sorted(set(raw["events"]) - set(raw["current"])),
                counts=raw["counts"], issues=raw["issues"])


def write_table(path, labels, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(labels)
        for row in rows:
            writer.writerow(["'" + cell if isinstance(cell, str) and cell.lstrip().startswith(
                ("=", "+", "-", "@")) else cell for cell in row])


def preview(states, key, indexes, fields):
    columns = fields or ("name", "variant", "price", "priceCurrency", "sourceTime", "image")
    return json.dumps([{k: states[key][i].get(k) for k in columns} for i in indexes],
                      ensure_ascii=False, separators=(",", ":"))


def report(data, out, raw):
    audit = analyze(data, raw)
    stores, diffs = audit["stores"], audit["differences"]
    c, states = raw["counts"], raw["states"]
    grades = Counter(s["verdict"] for s in stores)
    categories = Counter(x["category"] for x in diffs)
    audit["summary"] = dict(storeVerdict=grades, categories=categories,
                            storesWithFlags=sum(bool(s["flags"]) for s in stores),
                            totalStores=len(stores), totalDishes=sum(s["dishes"] for s in stores))
    priorities = [x for x in diffs if x["priority"]]
    audit["summary"]["priority"] = Counter(x["priority"] for x in priorities)
    sample_missing = []
    for sample_id, info in raw["samples"].items():
        for dish in states[info["hash"]]:
            for path in sorted(photos(dish)):
                status = photo_status(data.parent, path)
                if status != "存在":
                    sample_missing.append(dict(sample=sample_id, image=path, status=status))
    audit["missingSamplePhotos"] = sample_missing
    output(out / "历史异常.json", audit)
    write_table(out / "逐店追查.csv", "BV 店名 现有菜品 保存历史 人工快照 正式旧表次数 镜像旧表次数 已完成 完成版本指针变化 完成后菜品版本差异 警示 结论 高可信项 待判断项 材料不足项 常规项 最早观察 最晚历史观察".split(),
                ([s["bv"], s["name"], s["dishes"], s["history"], s["samples"], s["formalBackups"],
                  s["mirrorBackups"], s["completed"], s["progressVersionDrift"], s["snapshotDishDrift"], "、".join(s["flags"]),
                  s["verdict"], *(s["counts"].get(k, 0) for k in (HIGH, CHECK, UNKNOWN, ORDINARY)),
                  s["first"], s["last"]] for s in stores))
    write_table(out / "差异与恢复建议.csv", "BV 店名 菜名 规格 类别 重点信号 有历史或快照同版佐证 判定 说明 旧观察时间 证据引用 字段 历史值 当前值 不再关联的旧图 旧菜品摘要 现菜品摘要".split(),
                ([x["bv"], x["store"], x["dish"], x["variant"], x["category"], x["priority"], x["directSource"], x["confidence"],
                  x["reason"], x["at"], x["ref"], "、".join(x["fields"]),
                  preview(states, x["oldHash"], x["oldRows"], x["fields"]),
                  preview(states, x["newHash"], x["newRows"], x["fields"]),
                  json.dumps(x["historicalPhotos"], ensure_ascii=False), x["oldHash"], x["newHash"]]
                 for x in sorted(diffs, key=lambda x: (HIGH, CHECK, UNKNOWN, ORDINARY).index(x["confidence"]))))
    unlinked = [s for s in stores if not s["history"] and not s["samples"]]
    md = [
        "# 菜品历史异常追查", "",
        f"本次只读比对 {len(stores)} 家正式店的 {sum(s['dishes'] for s in stores)} 条现存菜品，"
        f"其中 {sum(s['completed'] for s in stores)} 家标记完成。没有还原记录、改变核对状态或启动分析。", "",
        "## 来源及覆盖", "",
        f"- 保存历史涉及 {c.get('historyStores', 0)} 家、{c.get('historyEntries', 0)} 条提交前记录。"
        f"另读 {c.get('dish-review-history-backup', 0)} 份历史备份、{c.get('sample', 0)} 份人工快照和 "
        f"{c.get('review-progress-backup', 0) + c.get('dish-review-progress-backup', 0)} 份进度备份。",
        f"- 已读正式门店及人工镜像备份各 {c.get('restaurants-backup', 0)}、{c.get('confirmed-restaurants-backup', 0)} 份，"
        f"另读 {c.get('restaurants-extra', 0) + c.get('confirmed-restaurants-extra', 0)} 份旁存旧表。"
        f"无保存历史和人工快照 {len(unlinked)} 家，其中 {sum(bool(x['formalBackups'] or x['mirrorBackups']) for x in unlinked)} 家有旧表可对照。",
        f"- 旧资料中另有 {len(audit['outsideCurrent'])} 个不在当前正式名单的 BV，仅列入 JSON 备查，禁止据此推断误删或重新入图。"
        f"文件、标识或摘要校验警示共 {len(raw['issues'])} 条，详见 JSON 的 issues。", "",
        "## 判定", "", "|逐店最高风险|门店|差异条目|", "|---|---:|---:|",
        *[f"|{grade}|{grades[grade]}|{sum(x['confidence'] == grade for x in diffs)}|"
          for grade in (HIGH, CHECK, UNKNOWN, ORDINARY)], "",
        f"结合旧正式表、保存历史和快照观察到 {len(audit['transitions'])} 次内容版本变化，含过渡状态。"
        f"有 {sum(s['snapshotDishDrift'] for s in stores)} 家当前菜品摘要与完成快照不同，可能来自后续正常维护。", "",
        "|差异类别|涉及店数|条目数|", "|---|---:|---:|",
        *[f"|{key}|{len({x['bv'] for x in diffs if x['category']==key})}|{n}|" for key, n in categories.most_common()], "",
        f"完成版本指针与快照的整店哈希有 {sum(s['progressVersionDrift'] for s in stores)} 家不同。"
        "迁移工具可单独更新版本指针，因此不作为快照损坏依据。"
        f"人工快照中无法定位的图片引用 {len(sample_missing)} 条，涉及 {len({x['sample'].split('-')[0] for x in sample_missing})} 家，见 JSON 的 missingSamplePhotos。", "",
        "## 优先复核", "",
        "下表只列便于定向检查的信号。人工确认标志为否不代表报价一定有误。确认标志为真也不能替代原片核对。", "",
        "|观察信号|店数|条数|", "|---|---:|---:|",
        *[f"|{k}|{len({x['bv'] for x in priorities if x['priority']==k})}|{v}|"
          for k, v in audit["summary"]["priority"].most_common()], "",
        *[f"- {x['store']}（{x['bv']}） {x['dish']} {x['variant']} · {x['priority']}。"
          + (f"当前报价 {states[x['newHash']][x['newRows'][0]].get('price')} "
             f"{states[x['newHash']][x['newRows'][0]].get('priceCurrency') or '币种待查'}，"
             f"依据「{states[x['newHash']][x['newRows'][0]].get('priceEvidence') or '未提供'}」。" if x["category"] == "价格" else "")
          for x in priorities if "已有确认" not in x["priority"]], "",
        *[f"- {s['name']}（{s['bv']}） {'、'.join(s['flags'])}" for s in stores if s["flags"]],
        *[f"- {x['store']}（{x['bv']}） {x['dish']} {x['variant']}。{x['reason']}。依据 {x['ref']}"
          for x in diffs if x["confidence"] == HIGH],
        "", "## 如何解读和核实", "",
        "- 按 BV、完整菜名和规格精确对照。旧菜名未匹配可能是改名或主动删除，同名多规格、共享图片或时间只能提示复查。没有操作意图日志时不判为确定误删。"
        "历史单次整表保存可能同时产生多条差异，各类别店数不能相加。",
        "- 高可信仅限有保存历史或人工快照佐证、已核菜主图及价格、描述、时间和证据未变、附图同时清空且旧图仍在的情况。"
        "仍需人工查看图片和修改意图。其余有疑问的旧值不应直接覆盖新值。",
        "- 待判断项先对照来源和当前菜品。金额变化核对币种、数量、原始报价时间及证据，图片变化核对旧图画面与归属，"
        "旧名先查规格和同一时刻的其他菜。待核菜只考虑恢复为待核。补全字段、描述更新、新增及通过核对列为常规变更，不代表内容已复核。",
        "- 保存历史为保存前状态，备份按文件名北京时间，快照按记录时间统一到东八区，旁存旧表只有秒级时间。"
        "同源相同内容压缩为首末观察，镜像仅补证，时序为观测边界，不能证明某次点击导致某项变更。",
        "- 差异表按每店每菜每类取与现状不同的最近旧值，可能包含已撤销过的暂时修改。完整中间状态见 JSON 的 transitions。"
        "历史证据内 files 保存原文件 SHA-256，states 按菜品数组规范化哈希索引，行号从 0 起。仅检查缺失关联的本地文件存在性，未核验画面或价格真实性。", "",
        "[逐店追查](逐店追查.csv) · [差异与恢复建议](差异与恢复建议.csv) · [历史异常](历史异常.json) · [历史证据](历史证据.json)",
    ]
    (out / "菜品历史追查报告.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(audit["summary"], ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="只读项目根目录")
    parser.add_argument("--out", type=Path, required=True, help="项目外报告目录")
    args = parser.parse_args()
    data, out = locations(args.source, args.out)
    raw = collect(data)
    output(out / "历史证据.json", raw)
    report(data, out, raw)
    if raw["issues"]:
        raise SystemExit("部分输入存在警示，详见历史异常.json")


if __name__ == "__main__":
    main()
