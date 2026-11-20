"""Independent text/visual recall ledger. Never publishes or mutates analysis caches.

Scene navigation deliberately knows nothing about captions or extracted dishes.
Preparing a frame/contact sheet is NOT evidence that anyone has viewed it.
"""
import argparse
import bisect
import hashlib
import html
import json
import math
import os
import re
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps
from audit_dish_recall import canonical, candidate_key, raw_records

VERSION = 'blindspot-ledger-1'
NARRATION = re.compile(r'我觉得|你觉得|上购物|再搜|拿来卖|大卖|配着|上面|里面|主要|味道|口感|非常|就是|这个|那个|看过|还有|人均|服务费|套餐|总共|合计|实收|支付|搜一下|请勿|吸烟|真探|仁杰|bilibili', re.I)
EVENT_HINT = re.compile(r'点了|点的是|点一个|上来|上菜|这道|这盘|这碗|来一份|一份|一只|再来|尝一|吃一|块钱|\d+元')
VALID_ID = re.compile(r'BV[0-9A-Za-z]{10}')


def read(path, default=None):
    return json.loads(Path(path).read_text('utf-8-sig')) if Path(path).is_file() else default


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), 'utf-8')
    os.replace(temporary, path)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def local(root, relative):
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('path escapes project')
    return path


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def frames_of(data, root=None):
    source = data.get('frameTimes', {})
    rows = [{'image': k, 'time': t} for k, t in source.items()] if isinstance(source, dict) else source
    result = []
    for row in rows:
        if not isinstance(row, dict) or not finite(row.get('time')) or not row.get('image'):
            continue
        try:
            present = root is None or local(root, row['image']).is_file()
        except ValueError:
            present = False
        if present:
            result.append({'image': row['image'], 'time': row['time']})
    return sorted(result, key=lambda r: (r['time'], r['image']))


def caption_index(data):
    return list(raw_records(data))


def name_check(row, records, duration):
    name, variant = candidate_key(row)
    stamp = row.get('nameEvidenceTime', row.get('sourceTime'))
    if not finite(stamp) or duration and stamp > duration:
        return None, 'missing-or-invalid-name-time'
    if row.get('contextUncertain') or row.get('mentionRole') in ('comparison', 'uncertain', 'background'):
        return None, 'ownership-uncertain'
    if row.get('textSource') in ('menu', 'signage') or row.get('evidenceRole') in ('menu', 'signage'):
        return None, 'menu-or-signage'
    if not name or NARRATION.search(name) or not re.search(r'[\u4e00-\u9fffA-Za-z]{2}', name):
        return None, 'incomplete-or-narrative-name'
    # A declaration in a candidate is not enough: find a timed original record.
    matches = [r for r in records if finite(r.get('time')) and abs(r['time']-stamp) <= 1.1
               and name in canonical(r.get('text'))]
    if not matches:
        return None, 'no-timed-contiguous-original'
    # Preserve exact original spellings. Do not merge phonetic variants.
    raw = min(matches, key=lambda r: abs(r['time']-stamp))
    return {'name': name, 'variant': variant, 'time': stamp, 'raw': raw['text'],
            'source': raw['source'], 'image': raw.get('image', ''),
            'evidenceStatus': 'structurally-complete-needs-ownership-review'}, None


def count_names(data, manual):
    records = caption_index(data)
    duration = data.get('media', {}).get('duration', 0)
    saved, drafts, rejected, uncertain_labels = [], [], [], []
    for group, rows in [('saved', manual), ('draft', data.get('dishCandidates', []))]:
        for i, row in enumerate(rows):
            item, reason = name_check(row, records, duration)
            if item and group == 'draft' and row.get('reviewTier') == 'clue':
                uncertain_labels.append({**item, 'origin':group,'recordIndex':i})
                item,reason=None,'unconfirmed-clue-does-not-inflate-complete-count'
            if item:
                (saved if group == 'saved' else drafts).append({**item, 'origin': group, 'recordIndex': i})
            else:
                rejected.append({'origin': group, 'recordIndex': i, 'name': row.get('name'), 'reason': reason})
    base_set = lambda rows: {r['name'] for r in rows}
    return {'savedComplete': len(base_set(saved)), 'draftComplete': len(base_set(drafts)),
            'unionComplete': len(base_set(saved + drafts)),
            'specificationRecords': len({(r['name'], r['variant']) for r in saved + drafts}),
            'names': sorted(base_set(saved + drafts)), 'records': saved + drafts, 'rejected': rejected,
            'unconfirmedCompleteLookingLabels':uncertain_labels,
            'incompleteOrUncertain': len(rejected), 'countCaveat': '完整名为保守待复核计数，仍须查归属；疑似线索不抬高计数，画面核实后单独计入；异读不做模糊合并'}


def intervals(duration, width=30, overlap=2):
    result, start = [], 0.0
    while start < duration:
        end = min(duration, start + width)
        result.append([round(start, 6), round(end, 6)])
        if end >= duration:
            break
        start = end - overlap
    return result


def union(intervals_):
    result = []
    for a, b in sorted(intervals_):
        if b <= a:
            continue
        if result and a <= result[-1][1] + 1e-6:
            result[-1][1] = max(result[-1][1], b)
        else:
            result.append([a, b])
    return result


def uncovered(duration, intervals_):
    result, last = [], 0
    for a, b in union([[max(0,a),min(duration,b)] for a,b in intervals_]):
        if a > last + 1e-6:
            result.append([last, a])
        last = max(last,b)
    if last < duration - 1e-6:
        result.append([last,duration])
    return result


def visual_navigation(frames, duration, profiles=None):
    """Select every <=5 sec plus independent image changes, never caption-driven."""
    if not frames:
        return {'overview': [], 'sceneChanges': [], 'materialGaps': [[0,duration]], 'maxOverviewGap': duration}
    profiles = profiles or {}
    ticks, last = [dict(frames[0], reason='fixed-5s')], frames[0]['time']
    for frame in frames[1:]:
        # Choose last available frame BEFORE five seconds to avoid rounding gaps.
        if frame['time']-last >= 4.5:
            ticks.append(dict(frame, reason='fixed-5s')); last=frame['time']
    if ticks[-1]['time'] != frames[-1]['time']:
        ticks.append(dict(frames[-1], reason='end'))
    changes, previous, last_change = [], None, -10
    for frame in frames:
        phash = profiles.get(frame['image'], {}).get('phash')
        if not phash:
            continue
        try:
            current = int(phash, 16)
        except (TypeError, ValueError):
            continue
        if previous is not None and (previous ^ current).bit_count() >= 22 and frame['time']-last_change >= 1:
            changes.append(dict(frame, reason='perceptual-change-navigation-only')); last_change=frame['time']
        previous=current
    points=[0,*[r['time'] for r in frames],duration]
    gaps=[[a,b] for a,b in zip(points,points[1:]) if b-a>1.1]
    overview_points=[0,*[r['time'] for r in ticks],duration]
    return {'overview': ticks, 'sceneChanges': changes, 'materialGaps': gaps,
            'maxOverviewGap': max(b-a for a,b in zip(overview_points,overview_points[1:])),
            'sceneCaveat': '图像变化仅供定位，不代表换菜；无文字也保留固定概览图'}


def signal_hints(data):
    rows = []
    for r in raw_records(data):
        if EVENT_HINT.search(r.get('text','')):
            rows.append({**r, 'usage': 'navigation-only'})
    for r in data.get('transcript', {}).get('segments', []):
        if finite(r.get('start')) and EVENT_HINT.search(r.get('text','')):
            rows.append({'text': r['text'], 'time': r['start'], 'end': r.get('end'),
                         'source': 'speech-navigation-only', 'usage': 'not-name-evidence'})
    return rows


def apply_findings(ledger, notes):
    """Only explicit reviewer input may declare a viewed interval or appearance."""
    duration = ledger['duration']
    viewed, dense = [], []
    for note in notes.get('viewedIntervals', []):
        a,b=note['start'],note['end']
        if not finite(a) or not finite(b) or not 0<=a<b<=duration+.001 or b-a>30.001:
            raise ValueError('review interval must be within duration and at most 30 seconds')
        if not note.get('evidence') or not note.get('reviewer') or note.get('mode') not in ('overview','dense-frames','clip'):
            raise ValueError('review interval needs mode, reviewer and evidence')
        viewed.append([a,b])
        if note['mode'] in ('dense-frames','clip'):
            dense.append([a,b])
    appearances=[]
    for item in notes.get('appearances', []):
        if not finite(item.get('start')) or not finite(item.get('end')) or not 0<=item['start']<=item['end']<=duration+.001:
            raise ValueError('invalid appearance interval')
        if not item.get('images') or not item.get('reason'):
            raise ValueError('appearance needs original frames and reason')
        if item.get('name') and (not item.get('raw') or item['name'] not in item['raw']):
            raise ValueError('named appearance needs contiguous raw name evidence')
        if not item.get('name'):
            is_food=item.get('verdict')=='unnamed-visual' and item.get('role') in ('serving','presentation','tasting')
            item={**item,'label':'未命名菜品画面' if is_food else '辅助画面/归属待查','selected':False}
        appearances.append(item)
    ledger.update(viewedIntervals=notes.get('viewedIntervals',[]), appearances=appearances,
                  unviewedIntervals=uncovered(duration,viewed), denseUnviewedIntervals=uncovered(duration,dense))
    ledger['imageOnlyClues']=sum(a.get('label')=='未命名菜品画面' for a in appearances)
    ledger['reviewedCompleteNames']=sorted({canonical(r['name']) for r in appearances if r.get('name')
        and r.get('verdict') in ('confirmed-omission','covered','field-issue','restored','name-correction')
        and r.get('role') in ('order','serving','presentation','tasting')})
    ledger['reviewedCompleteCount']=len(ledger['reviewedCompleteNames'])
    linked=[[r['start'],r['end']] for r in appearances if r.get('role') in ('serving','presentation','tasting')]
    ledger['unlinkedAppearanceIntervals']=uncovered(duration,linked)
    ledger['longUnlinkedIntervals']=[r for r in ledger['unlinkedAppearanceIntervals'] if r[1]-r[0]>=20]
    ledger.pop('conclusion',None)
    ledger['reviewStatus']='needs-review'
    if not ledger['unviewedIntervals']:
        ledger['reviewStatus']='overview-reviewed-needs-dense-followup'
    unresolved=[r for r in appearances if r.get('verdict') in ('uncertain','unnamed-visual','needs-context')]
    if notes.get('finalConclusion') and not ledger['unviewedIntervals'] and not unresolved and notes.get('resolvedAllOverviewAmbiguities'):
        ledger['reviewStatus']='reviewed-within-recorded-scope'
        ledger['conclusion']=notes['finalConclusion']
    # Finishing the material review is distinct from resolving an unknown name.
    # Evidence limits remain visible and never become a no-omission conclusion.
    ledger.pop('reviewPassCloseout',None)
    closeout=notes.get('reviewPassCloseout')
    if closeout:
        if ledger['unviewedIntervals'] or not closeout.get('reason') or not closeout.get('closedAt'):
            raise ValueError('audit closeout requires a fully viewed timeline and explicit dated reason')
        if closeout.get('remainingEvidenceIssues')!=len(unresolved):
            raise ValueError('audit closeout evidence issue count disagrees')
        expected='closed-with-evidence-limits' if unresolved else 'closed-within-scope'
        if closeout.get('status')!=expected:
            raise ValueError('audit closeout must preserve unresolved evidence limits')
        if unresolved and any(a.get('reviewDisposition')!='evidence-insufficient-after-local-review' or not a.get('checkedSources') for a in unresolved):
            raise ValueError('unresolved material must have an actual review disposition')
        ledger['reviewPassCloseout']=closeout
    ledger['reviewPassClosed']=ledger['reviewStatus']=='reviewed-within-recorded-scope' or bool(closeout)
    return ledger


def record_findings(root, output, findings):
    root,output=Path(root).resolve(),Path(output).resolve()
    summary=read(output/'summary.json');receipts=[]
    for vid,notes in findings.items():
        if vid in summary['archivedProtected'] or vid in summary['pausedUnscanned']:
            raise ValueError('protected or unscanned store')
        path=output/'stores'/f'{vid}.json';ledger=read(path)
        if notes.get('sourceHash')!=ledger['sourceHash']:
            raise ValueError('finding does not identify source snapshot')
        for appearance in notes.get('appearances',[]):
            for im in appearance.get('images',[]):
                if f'/{vid}/' not in im.replace('\\','/') or not local(root,im).is_file():
                    raise ValueError('appearance image must exist in the same video')
        apply_findings(ledger,notes);write(path,ledger)
        write(output/'findings'/f'{vid}.json',notes)
        for row in summary['rows']:
            if row['id']==vid:
                row.update(reviewStatus=ledger['reviewStatus'],imageOnlyClues=sum(r.get('label')=='未命名菜品画面' for r in ledger['appearances']),
                           reviewedCompleteCount=ledger['reviewedCompleteCount'],reviewPassClosed=ledger['reviewPassClosed'])
        receipts.append({'id':vid,'reviewStatus':ledger['reviewStatus'],'reviewedCompleteCount':ledger['reviewedCompleteCount']})
    summary['ledgerPreparationComplete']=summary.get('complete',False)
    summary['auditComplete']=all(r['reviewStatus']=='reviewed-within-recorded-scope' for r in summary['rows'])
    summary['auditPassComplete']=all(r.get('reviewPassClosed',r['reviewStatus']=='reviewed-within-recorded-scope') for r in summary['rows'])
    summary['viewedStores']=sum(r['reviewStatus']!='needs-review' for r in summary['rows'])
    summary['protectedUnchanged']=read(output/'protected-hashes.json')==protect(root)
    if not summary['protectedUnchanged']:
        raise ValueError('protected data changed')
    write(output/'summary.json',summary);report(output)
    return receipts


def contact_sheet(root, selected, output, title):
    if not selected:
        return []
    font_path=Path('C:/Windows/Fonts/msyh.ttc')
    font=ImageFont.truetype(str(font_path),19) if font_path.exists() else ImageFont.load_default()
    outputs=[]
    for page in range(0,len(selected),48):
        batch=selected[page:page+48];w,h=210,330;cols=6
        canvas=Image.new('RGB',(cols*w,math.ceil(len(batch)/cols)*h+40),'#eeeeee')
        draw=ImageDraw.Draw(canvas);draw.text((8,5),title,fill='black',font=font)
        for i,frame in enumerate(batch):
            x=(i%cols)*w;y=(i//cols)*h+40
            try:
                with Image.open(local(root,frame['image'])) as im:
                    thumb=ImageOps.contain(im.convert('RGB'),(w-6,h-30))
                canvas.paste(thumb,(x+(w-thumb.width)//2,y))
            except (OSError, ValueError):
                draw.text((x,y),'IMAGE ERROR',fill='red',font=font)
            draw.text((x+3,y+h-28),f"{frame['time']:.3f}s",fill='black',font=font)
        path=Path(str(output)+f'-{page//48+1}.jpg');path.parent.mkdir(parents=True,exist_ok=True)
        canvas.save(path,quality=88)
        outputs.append(str(path))
    return outputs


def protect(root):
    progress=read(root/'data/dish-review-progress.json',{})
    paths=[root/'data'/n for n in ('restaurants.json','confirmed-restaurants.json','dish-review-progress.json')]
    for vid,state in progress.items():
        if state.get('state')=='completed':
            paths += [root/'analysis-results'/f'{vid}.json',root/'analysis-work'/vid/'result.json']
    return {str(p.relative_to(root)):digest(p) for p in paths if p.is_file()}


def build(root, output, findings=None, sheets=False):
    root,output=Path(root).resolve(),Path(output).resolve()
    if output.exists():
        raise ValueError('use a new output directory to preserve audit baselines')
    output.mkdir(parents=True)
    baseline=protect(root);write(output/'protected-hashes.json',baseline)
    old=read(root/'work/recall-audit-after-20261027/summary.json',{})
    first={r['id'] for r in old.get('rows',[]) if r.get('ordinary',99)<3}
    archived=read(root/'data/dish-review-progress.json',{})
    notes=read(Path(findings),{}) if findings else {}
    summary={'version':VERSION,'projectRoot':str(root),'createdAt':datetime.now().isoformat(),'complete':False,'rows':[],'pausedUnscanned':[],
             'archivedProtected':[],'originalPriorityIds':sorted(first)}
    for store in read(root/'data/restaurants.json',[]):
        vid=store['sourceVideoId']
        if not VALID_ID.fullmatch(vid):
            raise ValueError('bad video ID')
        if archived.get(vid,{}).get('state')=='completed':
            summary['archivedProtected'].append(vid);continue
        source=root/'analysis-results'/f'{vid}.json';data=read(source,{})
        if not data.get('analysisComplete') or not data.get('frameCoverage',{}).get('complete'):
            summary['pausedUnscanned'].append(vid);continue
        counts=count_names(data,store.get('dishes',[]))
        frames=frames_of(data,root);duration=float(data.get('media',{}).get('duration') or data.get('frameCoverage',{}).get('duration') or 0)
        profiles=read(root/'analysis-work'/vid/'frame-visual-scores.json',{}).get('frames',{})
        nav=visual_navigation(frames,duration,profiles)
        priority=vid in first or counts['unionComplete']<3
        video=root/'analysis-work'/vid/'video.m4s'
        ledger={'version':VERSION,'id':vid,'name':store['name'],'duration':duration,'sourceHash':digest(source),
                'sourceAnalysisRevision':data.get('analysisRevision'),'counts':counts,'priority':priority,
                'priorityReasons':(['original-under-three-ordinary'] if vid in first else [])+(['under-three-complete-names'] if counts['unionComplete']<3 else []),
                'video':str(video.relative_to(root)) if video.is_file() else None,'videoStatus':'local-unvalidated' if video.is_file() else 'missing',
                'frames':frames,'navigation':nav,'segments':[{'start':a,'end':b,'status':'not-viewed'} for a,b in intervals(duration)],
                'navigationHints':signal_hints(data),'imageOnlyClues':0}
        apply_findings(ledger,notes.get(vid,{}))
        ledger['imageOnlyClues']=sum(r.get('label')=='未命名菜品画面' for r in ledger['appearances'])
        if sheets and priority:
            ledger['overviewSheets']=[str(Path(p).relative_to(output)) for p in contact_sheet(root,nav['overview'],output/'sheets'/vid,store['name']+' '+vid)]
        write(output/'stores'/f'{vid}.json',ledger)
        summary['rows'].append({k:ledger[k] for k in ('id','name','duration','priority','priorityReasons','reviewStatus','imageOnlyClues') } | {
            'savedComplete':counts['savedComplete'],'draftComplete':counts['draftComplete'],'unionComplete':counts['unionComplete'],
            'incompleteOrUncertain':counts['incompleteOrUncertain'],'specificationRecords':counts['specificationRecords'],
            'materialGaps':nav['materialGaps'],'overviewSheets':ledger.get('overviewSheets',[])})
        write(output/'summary.json',summary)
        print(json.dumps({'id':vid,'count':counts['unionComplete'],'priority':priority},ensure_ascii=True),flush=True)
    summary['rows'].sort(key=lambda r:(not r['priority'],r['unionComplete'],r['id']))
    summary.update(complete=True,ledgerPreparationComplete=True,auditComplete=False,
                   total=len(summary['rows']),priorityCount=sum(r['priority'] for r in summary['rows']),
                   countsHistogram=dict(Counter(r['unionComplete'] for r in summary['rows'])),
                   protectedUnchanged=baseline==protect(root))
    if not summary['protectedUnchanged']:
        raise RuntimeError('protected files changed concurrently; audit publication stopped')
    write(output/'summary.json',summary)
    report(output)
    return summary


def report(output):
    output=Path(output);s=read(output/'summary.json')
    lines=['# 菜名不足三道与独立画面盲区审计','',
           '完整菜名计数只说明原文与时间结构可追溯，不是人工确认菜数。图像导航生成不等于已经看片。',
           f"已扫描{s['total']}家，首轮重点{s['priorityCount']}家，未扫描{len(s['pausedUnscanned'])}家保持暂停，人工完成{len(s['archivedProtected'])}家保护。",'',
           '数字是保守结构初筛，不把尚未确认的完整外观线索当作确认菜名；各店实际查看后确认的名称另列。', '',
           '|店铺|已保存完整名|草稿完整名|合并基础名|规格记录|首轮|检查状态|', '|---|---:|---:|---:|---:|---|---|']
    status_labels={'needs-review':'尚未看概览','overview-reviewed-needs-dense-followup':'概览已看，待密集复查','reviewed-within-recorded-scope':'已形成限定范围结论'}
    for r in s['rows']:
        ledger=read(output/'stores'/f"{r['id']}.json")
        lines.append(f"|{r['name']} {r['id']}|{r['savedComplete']}|{r['draftComplete']}|{r['unionComplete']}|{r['specificationRecords']}|{'重点' if r['priority'] else '常规'}|{status_labels[ledger['reviewStatus']]}|")
        if ledger.get('reviewPassCloseout',{}).get('status')=='closed-with-evidence-limits':
            lines[-1]=lines[-1].replace(status_labels[ledger['reviewStatus']], '本轮材料已查完，仍有证据不足项')
    lines += ['', '## 已实际查看的店铺与逐条结论', '', '未命名画面区间不是新增菜品数量。概览采样4.5秒，密集帧采样频率以每条记录为准；没有观看的连续视频不能记为已看。', '']
    for r in s['rows']:
        ledger=read(output/'stores'/f"{r['id']}.json")
        if not ledger.get('viewedIntervals'):
            continue
        lines += [f"### {r['name']} {r['id']}", '',
                  f"[打开图文账本](pages/{r['id']}.html)；实际核对的完整名称：{'、'.join(ledger['reviewedCompleteNames']) or '尚无'}。", '',
                  f"检查状态：{status_labels[ledger['reviewStatus']]}；未看概览区间{len(ledger['unviewedIntervals'])}段，未密集复查区间{len(ledger['denseUnviewedIntervals'])}段。", '']
        for a in ledger['appearances']:
            lines.append(f"- {a['start']}—{a['end']}秒：{a.get('name') or a.get('label')}；{a['verdict']}。{a['reason']}")
        if ledger.get('conclusion'):
            lines += ['',ledger['conclusion']]
        elif ledger.get('reviewPassCloseout'):
            lines += ['', '本轮材料检查结束，仍有限制：'+ledger['reviewPassCloseout']['reason']]
        lines.append('')
    (output/'逐店盲区报告.md').write_text('\n'.join(lines)+'\n','utf-8')
    # Standalone HTML: no server, fetch or writes required. Review exports are explicit.
    for r in s['rows']:
        ledger=read(output/'stores'/f"{r['id']}.json")
        root=Path(s['projectRoot'])
        relative=os.path.relpath(root,output/'pages').replace('\\','/')+'/'
        template=Path(__file__).with_name('blindspot_review_page.html').read_text('utf-8')
        audio=root/'analysis-work'/r['id']/'audio.m4s'
        ledger['audio']=str(audio.relative_to(root)).replace('\\','/') if audio.is_file() else None
        data=json.dumps(ledger,ensure_ascii=False).replace('<','\\u003c')
        text=template.replace('__DATA__',data).replace('__ROOT__',json.dumps(relative))
        path=output/'pages'/f"{r['id']}.html";path.parent.mkdir(exist_ok=True);path.write_text(text,'utf-8')
    status_labels={'needs-review':'尚未查看概览','overview-reviewed-needs-dense-followup':'概览已看，待密集复查','reviewed-within-recorded-scope':'已形成限定范围结论'}
    def visible_status(row):
        ledger=read(output/'stores'/f'{row["id"]}.json')
        return '本轮材料已查完，仍有证据不足项' if ledger.get('reviewPassCloseout',{}).get('status')=='closed-with-evidence-limits' else status_labels[row['reviewStatus']]
    entries=''.join(f'<li><a href="pages/{r["id"]}.html">{html.escape(r["name"])}：基线{r["unionComplete"]}个完整名</a> · {visible_status(r)} · {"首轮重点" if r["priority"] else "常规"}</li>' for r in s['rows'])
    viewed=sum(r['reviewStatus']!='needs-review' for r in s['rows'])
    head=f'已准备{s["total"]}家账本，首轮重点{s["priorityCount"]}家，已实际看概览{viewed}家；概览和材料生成都不代表整店核查完成。{len(s["pausedUnscanned"])}家未完成扫描继续暂停。'
    dense_count=sum(not read(output/'stores'/f'{r["id"]}.json')['denseUnviewedIntervals'] for r in s['rows'])
    scoped=sum(r['reviewStatus']=='reviewed-within-recorded-scope' for r in s['rows'])
    ledgers=[read(output/'stores'/f'{r["id"]}.json') for r in s['rows']]
    closed=sum(l.get('reviewPassClosed',False) or l['reviewStatus']=='reviewed-within-recorded-scope' for l in ledgers)
    limits=sum(l.get('reviewPassCloseout',{}).get('status')=='closed-with-evidence-limits' for l in ledgers)
    pending=sum(l['reviewStatus']=='overview-reviewed-needs-dense-followup' and not l.get('reviewPassClosed') for l in ledgers)
    progress_html=(f'<section aria-label="核查进度"><h2>当前核查进度</h2><p>全片密集采样复查 {dense_count} 家 · '
        f'已形成限定范围结论 {scoped} 家 · 重点疑点待查 {pending} 家 · 尚未看概览 {s["total"]-viewed} 家</p>'
        f'<p>本轮材料检查结束 {closed}/{s["total"]} 家；其中 {limits} 家仍有证据不足项。检查结束不等于所有菜名已确认。</p>'
        '<p>结论只覆盖账本记录的采样和上下文；菜品仍需人工确认。每次报告保存后更新，刷新本页可看最新记录。</p>'
        '<a href="逐店盲区报告.md">逐店检查记录</a> · <a href="../视频盲区接续复查报告-20261028.md">复查报告与限制</a></section>')
    (output/'index.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>独立画面核查</title><style>body{font:16px system-ui;max-width:1000px;margin:20px auto;padding:16px;line-height:1.7}li{padding:10px 0;overflow-wrap:anywhere}a{color:#175e9a}section{background:#eff7ff;border:1px solid #b8d5ef;border-radius:12px;padding:16px;margin:18px 0}h2{font-size:20px;margin-top:0}</style><h1>独立画面盲区核查</h1><p>'+head+'</p>'+progress_html+'<p>点击店铺查看原图、菜品出现片段、疑点、实际查看区间和尚未查看区间；浏览器进度可保存及导出，不能直接发布菜品。</p><ul>'+entries+'</ul></html>','utf-8')



def dense(root, output, video_id, start, end, step=.5):
    if not VALID_ID.fullmatch(video_id) or not finite(start) or not finite(end) or not 0<end-start<=30:
        raise ValueError('valid BV and interval of at most 30 seconds required')
    ledger=read(Path(output)/'stores'/f'{video_id}.json')
    if end>ledger['duration']+.001:
        raise ValueError('interval outside video')
    selected=[r for r in ledger['frames'] if start<=r['time']<=end]
    # Existing PTS are authoritative. Never invent interpolated screenshot times.
    result=[];last=-100
    for f in selected:
        if f['time']-last>=step-.001:
            result.append(f);last=f['time']
    return contact_sheet(Path(root),result,Path(output)/'dense'/f'{video_id}-{start:g}-{end:g}',f'{video_id} {start:g}-{end:g}s dense existing PTS')


def clip(root, output, video_id, start, end):
    if not VALID_ID.fullmatch(video_id) or not finite(start) or not finite(end) or not 0<end-start<=30:
        raise ValueError('valid BV and interval of at most 30 seconds required')
    ledger=read(Path(output)/'stores'/f'{video_id}.json')
    if end>ledger['duration']+.001 or not ledger['video']:
        raise ValueError('video missing or interval outside duration')
    import imageio_ffmpeg
    ffmpeg=imageio_ffmpeg.get_ffmpeg_exe();root=Path(root)
    target=Path(output)/'clips'/f'{video_id}-{start:g}-{end:g}.mp4';target.parent.mkdir(exist_ok=True)
    args=[ffmpeg,'-v','error','-nostdin','-y','-ss',str(start),'-i',str(local(root,ledger['video']))]
    audio=root/'analysis-work'/video_id/'audio.m4s'
    if audio.is_file():
        args+=['-ss',str(start),'-i',str(audio),'-map','0:v:0','-map','1:a:0','-c:a','aac']
    else:
        args+=['-an']
    args+=['-t',str(end-start),'-c:v','libx264','-preset','fast','-crf','23','-movflags','+faststart',str(target)]
    subprocess.run(args,check=True,timeout=180,capture_output=True)
    write(target.with_suffix('.json'),{'videoId':video_id,'start':start,'end':end,'source':ledger['video'],
                                      'sourceMediaHash':digest(local(root,ledger['video'])),'reviewStatus':'generated-not-viewed'})
    return target


def refine(root, output, video_id, center):
    """At most 8 native frames around a suspicion. Decode and retain actual PTS."""
    if not VALID_ID.fullmatch(video_id) or not finite(center):
        raise ValueError('invalid video/time')
    root,output=Path(root).resolve(),Path(output).resolve()
    ledger=read(output/'stores'/f'{video_id}.json')
    if center>ledger['duration'] or not ledger['video']:
        raise ValueError('video unavailable or time out of range')
    import imageio_ffmpeg
    folder=output/'refined'/f'{video_id}-{center:g}';folder.mkdir(parents=True,exist_ok=True)
    ffmpeg=imageio_ffmpeg.get_ffmpeg_exe();entries=[]
    existing=[r['time'] for r in ledger['frames']]
    for request in [round(center-1+i*.25,6) for i in range(8)]:
        if not 0<=request<=ledger['duration']:
            continue
        # Reuse existing exact PTS rather than extracting the same picture again.
        match=next((r for r in ledger['frames'] if abs(r['time']-request)<.001),None)
        if match:
            entries.append({**match,'origin':'existing-PTS','requestedTime':request});continue
        target=folder/f'request-{request:.3f}.jpg'
        result=subprocess.run([ffmpeg,'-v','info','-nostdin','-y','-copyts','-ss',str(request),'-i',str(local(root,ledger['video'])),
                               '-frames:v','1','-vf','showinfo',str(target)],capture_output=True,text=True,timeout=90)
        stamps=re.findall(r'pts_time:([0-9.]+)',result.stderr)
        if result.returncode or not stamps or not target.is_file():
            entries.append({'requestedTime':request,'status':'failed','reason':'decode/no-actual-PTS'});continue
        entries.append({'requestedTime':request,'time':float(stamps[0]),'image':str(target.relative_to(root)).replace('\\','/'),
                        'origin':'native-resolution-decoded-PTS'})
    write(folder/'manifest.json',{'videoId':video_id,'center':center,'frames':entries,'reviewStatus':'generated-not-viewed'})
    return entries


def reocr(root, output, video_id, center):
    """Native full-frame OCR then re-read detected text boxes, audit folder only."""
    root,output=Path(root).resolve(),Path(output).resolve()
    manifest=read(output/'refined'/f'{video_id}-{center:g}'/'manifest.json',{})
    frames=[f for f in manifest.get('frames',[]) if f.get('origin')=='native-resolution-decoded-PTS']
    if not frames:
        raise ValueError('refine first; no native-resolution frames')
    models=root/'models/rapidocr'
    if len(list(models.glob('*.onnx')))<3:
        raise ValueError('local OCR models missing; no automatic download')
    from rapidocr import RapidOCR
    from rapidocr.utils.typings import ModelType,OCRVersion
    engine=RapidOCR(params={'Global.model_root_dir':str(models),'Det.ocr_version':OCRVersion.PPOCRV4,
        'Rec.ocr_version':OCRVersion.PPOCRV4,'Cls.ocr_version':OCRVersion.PPOCRV4,
        'Det.model_type':ModelType.MOBILE,'Rec.model_type':ModelType.MOBILE,'Cls.model_type':ModelType.MOBILE})
    rows=[]
    for frame in frames:
        path=local(root,frame['image']);result=engine(str(path))
        boxes=result.boxes.tolist() if hasattr(result.boxes,'tolist') else result.boxes or []
        lines=[]
        for i,text in enumerate(result.txts or []):
            box=boxes[i];score=float(result.scores[i]);row={'text':text,'box':box,'score':score}
            if score>=.5:
                with Image.open(path) as im:
                    x0=max(0,int(min(p[0] for p in box))-8);y0=max(0,int(min(p[1] for p in box))-8)
                    x1=min(im.width,int(max(p[0] for p in box))+8);y1=min(im.height,int(max(p[1] for p in box))+8)
                    crop=im.crop((x0,y0,x1,y1));crop_path=path.with_name(path.stem+f'-text-{i}.jpg');crop.save(crop_path)
                reread=engine(str(crop_path))
                row['cropRead']={'texts':list(reread.txts or []),'scores':[float(v) for v in (reread.scores or [])],
                                  'image':str(crop_path.relative_to(root)).replace('\\','/'),'offset':[x0,y0]}
            lines.append(row)
        rows.append({**frame,'lines':lines})
    target=output/'refined'/f'{video_id}-{center:g}'/'native-ocr.json'
    write(target,{'videoId':video_id,'frames':rows,'status':'completed','usage':'review-evidence-not-published'})
    return target


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['build','dense','clip','refine','reocr']);p.add_argument('--root',default=str(Path(__file__).resolve().parent));p.add_argument('--output',required=True);p.add_argument('--findings');p.add_argument('--sheets',action='store_true');p.add_argument('--id');p.add_argument('--start',type=float);p.add_argument('--end',type=float);p.add_argument('--step',type=float,default=.5);a=p.parse_args()
    if a.mode=='build':
        s=build(a.root,a.output,a.findings,a.sheets);print(json.dumps({k:v for k,v in s.items() if k!='rows'},ensure_ascii=True))
    elif a.mode=='dense':
        print(json.dumps(dense(a.root,a.output,a.id,a.start,a.end,a.step)))
    elif a.mode=='refine':
        print(json.dumps(refine(a.root,a.output,a.id,a.start),ensure_ascii=True))
    elif a.mode=='reocr':
        print(reocr(a.root,a.output,a.id,a.start))
    else:
        print(clip(a.root,a.output,a.id,a.start,a.end))
