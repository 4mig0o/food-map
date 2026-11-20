"""Generate the v55 coverage report without publishing any dishes."""
import json
import hashlib
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    backups = sorted((root / 'work').glob('cached-dishes-v55-*'))
    rows = []
    for path in sorted((root / 'analysis-results').glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if 'v55' not in data.get('analysisVersion', ''):
            continue
        old = next((b / path.name for b in backups if (b / path.name).is_file()), None)
        before = json.loads(old.read_text(encoding='utf-8-sig')) if old else {}
        candidates = data.get('dishCandidates', [])
        rows.append(dict(id=path.stem, before=[c['name'] for c in before.get('dishCandidates', [])],
                         after=[c['name'] for c in candidates],
                         candidates=sum(c.get('reviewTier') != 'clue' and not c.get('contextUncertain') for c in candidates),
                         clues=sum(c.get('reviewTier') == 'clue' and not c.get('contextUncertain') for c in candidates),
                         uncertain=sum(bool(c.get('contextUncertain')) for c in candidates),
                         excluded=[r for r in data.get('filteredMentions', []) if any(s in r.get('reason', '') for s in ('menu', 'comparison', 'signage'))]))
    hashes = {p: hashlib.sha256((root / 'data' / p).read_bytes()).hexdigest() for p in ('restaurants.json', 'confirmed-restaurants.json')}
    report = dict(restaurants=rows, hashes=hashes)
    (root / 'work/dish-context-v55-coverage.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 菜单与比较对象修复报告（v55）', '', f'重新提取 {len(rows)} 份完整缓存；候选均等待人工确认。', '', '| 视频 | 普通候选 | 待核线索 | 归属待确认 | 排除文字数 |', '|---|---:|---:|---:|---:|']
    lines += [f"| {r['id']} | {r['candidates']} | {r['clues']} | {r['uncertain']} | {len(r['excluded'])} |" for r in rows]
    lines += ['', '完整前后名称及逐条排除原文见同目录 dish-context-v55-coverage.json。', '排除文字数包含连续帧重复观察，不代表独立菜品数量。', '', '## 限制与后续', '', '背景区域与比较关系使用本地规则判断，尚未完成全量逐图人工验收。短字幕、OCR异读及复杂反向比较仍可能存在歧义。归属待确认默认折叠且不勾选；菜单不能自动提供报价。', '原批量任务已停止；先核对当前结果，再从页面每批3家继续。队列结束不等于完成菜品核对。', '', '## 正式数据指纹', '']
    lines += [f'- {p}: {value}' for p, value in hashes.items()]
    (root / 'work/dish-context-v55-report.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    print(json.dumps({'refreshed': len(rows), 'hashes': hashes}))


if __name__ == '__main__':
    main()
