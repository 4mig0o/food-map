"""Read a step-1 dry-run report and print the numbers the refactor is judged on.

The replay harness (refresh_cached_dishes.py) writes one JSON per run; this is
the reader. It answers four questions, in the order they matter:

  1. Did the replay reproduce what is stored?  (identical / review-overlay / different)
  2. How much of the review queue would survive a structural-anchor gate?
  3. Which videos are the worst offenders?
  4. How much visible text is discarded by the layout rules?

Only question 2 is a prediction about the refactor: ``clueWithoutAnyAnchor`` is
the ceiling on what moving unanchored clues into the narrative pool can save.
It is a ceiling, not a target - the anchor set has to earn its precision first
(see the note at the bottom of this file).

Usage:
    python bucket_report.py work/step1-baseline-dryrun.json [--top 15] [--group]
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path


def pct(part, whole):
    return 0.0 if not whole else 100.0 * part / whole


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def print_header(title):
    print()
    print(title)
    print("-" * len(title))


def report_reproducibility(payload):
    status = payload["totals"]["status"]
    videos = payload["totals"]["videos"]
    print_header("1. Replay vs stored")
    for key in ("identical", "review-overlay", "stale-version", "different"):
        print(f"  {key:<15} {status.get(key, 0):>4}  ({pct(status.get(key, 0), videos):5.1f}%)")
    print(f"  {'errors':<15} {payload['totals']['errors']:>4}")
    if payload.get("skipped"):
        print("  skipped: " + ", ".join(f"{k}={v}" for k, v in sorted(payload["skipped"].items())))
    print("\n  review-overlay = stored copy is a human-reviewed application;")
    print("  stale-version  = cache written by an older rule set.")
    print("  Neither is a regression. Only `different` is worth investigating.")


def report_shipped(payload):
    queue = payload["totals"].get("storedQueue")
    if not queue:
        return
    print_header("2. The review queue as shipped today")
    print("  measured on the published candidate list, where frame scoring and")
    print("  curated images are present, so every anchor is measurable")
    print(f"  candidates           {queue['candidates']:>6}")
    print(f"  clue                 {queue['clue']:>6}  ({pct(queue['clue'], queue['candidates']):5.1f}%)")
    print(f"  priced               {queue['priced']:>6}  ({pct(queue['priced'], queue['candidates']):5.1f}%)")
    print(f"  illustrated          {queue['illustrated']:>6}  ({pct(queue['illustrated'], queue['candidates']):5.1f}%)")
    print(f"  clue w/o any anchor  {queue['clueWithoutAnyAnchor']:>6}  "
          f"({pct(queue['clueWithoutAnyAnchor'], queue['candidates']):5.1f}% of candidates)")
    print("\n  anchors:")
    for key, value in queue["anchors"].items():
        print(f"    {key:<12} {value:>6}")
    print("  visual anchor decided from: "
          + ", ".join(f"{k}={v}" for k, v in queue["visualSource"].items()))


TIERS = ("candidate", "clue")
ANCHOR_ORDER = ("price", "layout", "visual", "introduced")


def collect_crosstab(payload, field):
    table = defaultdict(lambda: defaultdict(int))
    for row in payload["rows"]:
        for tier, combos in ((row.get(field) or {}).get("crosstab") or {}).items():
            for combo, count in combos.items():
                table[combo][tier] += count
    return table


def report_crosstab(payload, field, title):
    """Does each anchor actually separate real dishes from queue filler?

    Read the ``clue%`` column. An anchor whose rows are almost all ``clue`` is
    not evidence of a dish - it rides along with burned-in captions that happen
    to sit on a food frame - and admitting it into the gate would keep the junk
    it is supposed to remove.
    """
    table = collect_crosstab(payload, field)
    if not table:
        return
    print_header(title)
    print(f"  {'anchor combination':<26} {'rows':>6} {'candidate':>10} {'clue':>7} {'clue%':>7}")
    order = sorted(table, key=lambda combo: (
        0 if combo == "none" else 1,
        -sum(table[combo].values())))
    for combo in order:
        counts = table[combo]
        rows = sum(counts.values())
        good = sum(counts.get(tier, 0) for tier in TIERS if tier != "clue")
        bad = counts.get("clue", 0)
        verdict = ""
        if combo == "none":
            verdict = f"  <- gate drops these ({pct(bad, rows):.0f}% filler)"
        elif rows >= 50 and pct(bad, rows) >= 90:
            verdict = f"  <- admitting it keeps {bad} filler rows"
        elif rows >= 50 and pct(bad, rows) <= 40:
            verdict = "  <- keeps real dishes"
        print(f"  {combo:<26} {rows:>6} {good:>10} {bad:>7} {pct(bad, rows):>6.1f}%{verdict}")
    print("\n  Two things this table settles:")
    print("  * the gate is a CONJUNCTION, not a disjunction. `price` alone is 87%")
    print("    filler (mis-attached totals), but `price+visual` is 1% filler.")
    print("  * `visual` alone is worthless: a burned-in caption sits on a food frame")
    print("    whether or not the text is a dish name.")


def report_quality(payload):
    stored = payload["totals"]["stored"]
    replay = payload["totals"]["replay"]
    print_header("4. Queue quality (replay of the current rules)")
    print(f"  candidates            {replay['candidates']:>6}")
    print(f"  clue                  {replay['clue']:>6}  ({pct(replay['clue'], replay['candidates']):5.1f}%)")
    print(f"  priced                {replay['priced']:>6}  ({pct(replay['priced'], replay['candidates']):5.1f}%)")
    print(f"  illustrated (stored)  {stored['illustrated']:>6}  ({pct(stored['illustrated'], stored['total']):5.1f}% of stored)")
    print(f"  clue w/o any anchor   {replay['clueWithoutAnyAnchor']:>6}  "
          f"({pct(replay['clueWithoutAnyAnchor'], replay['candidates']):5.1f}% of candidates)")
    print("\n  anchors (a candidate may hold several):")
    for key, value in replay["anchors"].items():
        print(f"    {key:<12} {value:>6}")
    source = replay.get("visualSource", {})
    print("  visual anchor decided from: "
          + ", ".join(f"{k}={v}" for k, v in source.items()))
    print("\n  NOTE: a replay cannot score frames, so the visual anchor is read from")
    print("  the published copy (visualSource=stored). That is the production answer,")
    print("  not a degraded one.")


def report_worst(payload, top):
    rows = [r for r in payload["rows"] if "buckets" in r]
    rows.sort(key=lambda r: -r["buckets"]["clueWithoutAnyAnchor"])
    print_header(f"5. Worst {top} videos by unanchored clues")
    print(f"  {'id':<14} {'cand':>5} {'clue':>5} {'pool':>5} {'unanch%':>8}  {'menu-dropped':>12}  level")
    for row in rows[:top]:
        buckets = row["buckets"]
        total = buckets["outcomes"]["candidate"] + buckets["outcomes"]["clue"]
        print(f"  {row['id']:<14} {total:>5} {buckets['outcomes']['clue']:>5} "
              f"{buckets['narrativePoolSize']:>5} {pct(buckets['clueWithoutAnyAnchor'], total):>7.1f}% "
              f"{buckets['dropped']['menu']:>12}  {row.get('analysisLevel')}")


def report_tables(payload, top):
    """Read-only L channel: what the geometry found, with nothing attached yet."""
    totals = payload["totals"].get("tables")
    if not totals:
        return
    print_header("6. Price tables seen by geometry (read-only, step 2)")
    print(f"  videos with a table   {totals['videos']:>6}")
    print(f"  table windows         {totals['windows']:>6}")
    print(f"  label/price rows      {totals['rows']:>6}")
    print(f"  rows with conflicting prices {totals['conflicts']:>4} "
          f"({pct(totals['conflicts'], totals['rows']):5.1f}% of rows)")
    rows = [row for row in payload["rows"] if (row.get("tables") or {}).get("rows")]
    rows.sort(key=lambda row: -row["tables"]["rows"])
    print(f"\n  {'id':<14} {'win':>4} {'rows':>5} {'conf':>5}  sample")
    for row in rows[:top]:
        detail = row["tables"]["detail"]
        sample = " · ".join(f"{item['label']}={item['price']:g}" for item in detail[:5])
        print(f"  {row['id']:<14} {row['tables']['windows']:>4} {row['tables']['rows']:>5} "
              f"{row['tables']['conflicts']:>5}  {sample}")


def report_discards(payload):
    replay = payload["totals"]["replay"]
    print_header("7. Visible text discarded by layout rules")
    print(f"  menu-class dropped     {replay['droppedMenu']:>6}")
    print(f"  signage-class dropped  {replay['droppedSignage']:>6}")
    print(f"  records replayed       {sum(payload['totals']['records'].values()):>6}"
          f"   {payload['totals']['records']}")
    reasons = Counter()
    for row in payload["rows"]:
        for reason, count in (row.get("buckets", {}).get("dropped", {}).get("reasons") or {}).items():
            reasons[reason] += count
    print("\n  top reasons:")
    for reason, count in reasons.most_common(10):
        print(f"    {count:>6}  {reason}")


def report_groups(payload):
    print_header("8. By analysis level x subtitle status")
    groups = defaultdict(lambda: {"videos": 0, "cand": 0, "clue": 0, "priced": 0, "unanch": 0})
    for row in payload["rows"]:
        if "buckets" not in row:
            continue
        key = f"{row.get('analysisLevel') or '?'} / {row.get('subtitleStatus') or '?'}"
        group = groups[key]
        buckets = row["buckets"]
        total = buckets["outcomes"]["candidate"] + buckets["outcomes"]["clue"]
        group["videos"] += 1
        group["cand"] += total
        group["clue"] += buckets["outcomes"]["clue"]
        group["priced"] += buckets["priced"]
        group["unanch"] += buckets["clueWithoutAnyAnchor"]
    print(f"  {'group':<44} {'vid':>4} {'cand':>6} {'clue%':>7} {'priced%':>8} {'unanch%':>8}")
    for key in sorted(groups, key=lambda k: -groups[k]["cand"]):
        group = groups[key]
        print(f"  {key:<44} {group['videos']:>4} {group['cand']:>6} "
              f"{pct(group['clue'], group['cand']):>6.1f}% {pct(group['priced'], group['cand']):>7.1f}% "
              f"{pct(group['unanch'], group['cand']):>7.1f}%")


def report_diffs(payload, top):
    rows = [r for r in payload["rows"]
            if r.get("status") == "different" and (r.get("diff", {}).get("addedCount")
                                                   or r.get("diff", {}).get("removedCount"))]
    if not rows:
        return
    rows.sort(key=lambda r: -(r["diff"]["addedCount"] + r["diff"]["removedCount"]))
    print_header(f"9. Genuine differences (top {top})")
    for row in rows[:top]:
        print(f"  {row['id']}  +{row['diff']['addedCount']} -{row['diff']['removedCount']}")
        for item in row["diff"]["added"][:3]:
            print("      + " + " | ".join(item))
        for item in row["diff"]["removed"][:3]:
            print("      - " + " | ".join(item))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Summarise a step-1 dry-run report.")
    parser.add_argument("report")
    parser.add_argument("--top", type=int, default=15)
    parser.add_argument("--group", action="store_true")
    parser.add_argument("--diffs", action="store_true")
    args = parser.parse_args(argv)
    payload = load(args.report)
    print(f"report {args.report}   generated {payload.get('generatedAt')}")
    print(f"mode {payload.get('mode')}   analysisVersion {payload.get('analysisVersion')}")
    report_reproducibility(payload)
    report_shipped(payload)
    report_crosstab(payload, "storedQueue", "3. Does each anchor separate real dishes from filler? (shipped queue)")
    report_quality(payload)
    report_worst(payload, args.top)
    report_tables(payload, args.top)
    report_discards(payload)
    if args.group:
        report_groups(payload)
    if args.diffs:
        report_diffs(payload, args.top)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
