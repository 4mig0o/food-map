"""Independent recall screen: no import/call of the production dish extractor.

Find visible labels first, then compare *exact* names/specifications against every
destination. A machine suspicion is not a confirmed missing dish. Human findings
live in an explicit, separate findings file; raw observations are never discarded.
"""
import argparse
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

import cn2an


def read(path, default=None):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else default


def canonical(value):
    return re.sub(r'[\s，,。！!？?:：、]', '', str(value or '')).replace('(', '（').replace(')', '）')


def raw_records(data):
    for frame in data.get('ocr', {}).get('items', []):
        for line in frame.get('subtitleLines', []):
            yield {**line, 'time': frame.get('time'), 'image': frame.get('image', ''), 'source': 'ocr'}
    if data.get('subtitle', {}).get('usableForDishes'):
        for cue in data['subtitle'].get('cues', []):
            yield {**cue, 'time': cue.get('start'), 'source': 'bilibili-subtitle'}
    # Explicit visual re-readings remain distinct from both original OCR and CC.
    # They are created only by the audited overlay writer, with a source-image
    # digest and reviewer; the original OCR text is never changed.
    for reading in data.get('auditCaptionReadings', []):
        if reading.get('reviewer') and reading.get('imageHash') and reading.get('readAt'):
            yield {**reading,'source':'audit-frame-transcription'}


def discover(record):
    """Broad, independent screen. Does not decide whether the food was ordered."""
    raw = str(record.get('text', ''))
    text = re.sub(r'^(?:真探(?:唐仁杰)?|唐仁杰|bilibili)\s*', '', raw, flags=re.I).strip(' ，,。！!？?:：、')
    if not text or record.get('time') is None or re.search(r'bilibili|真探|仁杰', text, re.I):
        return None
    # Arabic prices may be unitless on burned-in captions. Chinese prices need a
    # currency unit; otherwise names such as 四喜/九转 would be split at a numeral.
    quoted = list(re.finditer(r'(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+)(?:块[0-9一二三四五六七八九](?:毛)?|块钱|元|块|钱)', text))
    bare = list(re.finditer(r'\d+(?:\.\d+)?', text))
    money = quoted[0] if quoted else next((m for m in bare if not re.match(r'(?:个|只|碗|份|串|条)',text[m.end():])),None)
    name = text[:money.start()] if money else text
    name = re.sub(r'(?:也是|售价|卖|是)$', '', name).strip(' ，,。:：')
    name = re.sub(r'^(?:他们家|这个叫|这道菜叫|这道叫|这道是|这是|点了一份|点的是|我们点了|这个|这盘|这碗|这份|一个|一份|来个|个)', '', name)
    spec = ''
    size = re.search(r'(小份|大份|中份|中例|小例|大例|半份|整份|半只|整只|一斤半|半斤|一斤)(?:的)?$', name)
    if size:
        spec, name = size.group(1), name[:size.start()]
        name=re.sub(r'(?:也是|售价|卖|是)$','',name)
    quantity = re.search(r'[0-9一二两三四五六七八九十]+(?:个|只|碗|份|串|条|块).{0,8}$', name)
    if quantity:
        name = name[:quantity.start()]
    if not re.fullmatch(r'[\u4e00-\u9fff]{2,48}', name):
        return None
    price = None
    if money:
        amount = money.group()
        try:
            parts = re.fullmatch(r'(.+?)块([0-9一二三四五六七八九])毛?', amount)
            def number(s):
                return Decimal(s) if re.fullmatch(r'\d+(?:\.\d+)?', s) else Decimal(str(cn2an.cn2an(s, 'smart')))
            price = float(number(parts[1]) + number(parts[2]) / 10) if parts else float(number(re.sub(r'(块钱|元|块|钱)$', '', amount)))
        except (ValueError, ArithmeticError, KeyError, IndexError):
            pass
    return {'name': name, 'variant': spec, 'price': price, 'kind': 'quote-label' if money else 'unpriced-label',
            'raw': raw, 'nameSpan': [raw.find(name), raw.find(name) + len(name)], **record}


def candidate_key(row):
    base = row.get('baseName') or row.get('name', '')
    spec = row.get('variant', '')
    if not spec:
        m = re.fullmatch(r'(.*?)（(.*?)）', canonical(base))
        if m:
            base, spec = m.groups()
    return canonical(base), canonical(spec)


def discovered_records(data):
    """Associate a detached *explicit size* quote without joining dish names."""
    records=sorted(raw_records(data),key=lambda r:r.get('time') or 0)
    labels=[item for row in records if (item:=discover(row))]
    for row in records:
        text=canonical(row.get('text'))
        m=re.fullmatch(r'(?:我这(?:是)?|这是|这)?(?P<size>小份|大份|中份|中例|小例|大例)(?:的)?(?P<value>[0-9一二两三四五六七八九十百]+)(?:块钱|元|块)(?:啊|呀|呢)?',text)
        if not m:continue
        nearby=[l for l in labels if l['source']==row['source'] and 0 < row['time']-l['time']<=5 and not re.search(r'我|这|份|块|元',l['name'])]
        if not nearby:continue
        latest=max(l['time'] for l in nearby);targets=[l for l in nearby if l['time']==latest]
        if len({l['name'] for l in targets})!=1:continue
        try:price=float(m['value']) if m['value'].isdigit() else float(cn2an.cn2an(m['value'],'smart'))
        except (ValueError,KeyError,IndexError):continue
        labels.append({**targets[0],'variant':m['size'],'price':price,'priceEvidence':row['text'],'priceTime':row['time'],'kind':'adjacent-size-quote'})
    return records,labels


def compare(label, candidates, manual=()):
    key = candidate_key(label)
    matches = [r for r in [*candidates, *manual] if candidate_key(r) == key]
    if not matches:
        # Similarity is diagnostic only, NEVER proof of coverage.
        related = [r.get('name') for r in candidates if label['name'] in str(r.get('name')) or str(r.get('baseName') or r.get('name')) in label['name']]
        return {'coverage': 'unmatched', 'relatedNames': related, 'verdict': 'unresolved',
                'reason': '需核对原图及上下文；名称子串和相似字不算已覆盖'}
    if label.get('price') is not None and not any(r.get('price') == label['price'] for r in matches):
        return {'coverage': 'field-difference', 'verdict': 'unresolved', 'reason': '名称规格相同，报价不一致或缺失，需核对报价归属'}
    return {'coverage': 'covered', 'verdict': 'covered', 'reason': '完整名称和规格精确匹配；不据此认证图片或归属正确'}


def review_priority(item):
    """Prioritize evidence structures, never food vocabulary or model output."""
    if item['verdict'] in {'covered','restored','field-restored','ocr-price-misread','normal-exclusion','insufficient-boundary'}:
        return 0
    if item['verdict'] in {'confirmed-omission','field-issue'}:
        return 3
    text=canonical(item['raw'])
    text=re.sub(r'^(?:真探唐仁杰|bilibili)', '', text,flags=re.I)
    quote=re.fullmatch(r'[\u4e00-\u9fff]{2,48}?(?:也是|售价|卖|是)?(?:\d+(?:个|只|碗|份))?(?:\d+(?:\.\d+)?(?:块[0-9一二三四五六七八九])?|[一二两三四五六七八九十百千]+(?:块[一二三四五六七八九])?)(?:元|块钱|块)?(?:一只|一个|一份|/中例|/小例|/大例)?',text)
    if quote and item['source']=='ocr' and (item.get('score') or 0)>=.9 and item.get('image'):
        return 2 if item['verdict']=='unresolved-context' else 3
    if re.match(r'^(?:这是|这个叫|这道叫|上来的是)[\u4e00-\u9fff]{2,20}$',text):
        return 2
    return 1


def audit_store(data, manual=(), findings=()):
    records,labels = discovered_records(data)
    episodes, latest = [], {}
    for item in labels:
        row={k:v for k,v in item.items() if k not in ('name','variant','price','kind')}
        key = (item['name'], item['variant'], item['price'], item['source'])
        old = latest.get(key)
        if old and item['time'] - old['endTime'] <= 1.6:
            old['endTime'] = item['time']; old['observations'].append(row)
        else:
            old = {**item, 'endTime': item['time'], 'observations': [row]}
            latest[key] = old; episodes.append(old)
    candidates = data.get('dishCandidates', [])
    decisions = data.get('candidateAudit', {}).get('decisions', [])
    for item in episodes:
        item.update(compare(item, candidates, manual))
        item['analysisCoverage'] = compare(item,candidates)['coverage']
        item['suspectType']='field-issue' if item['analysisCoverage']=='field-difference' else 'name-damage-or-merge' if item.get('relatedNames') else 'unmatched-label' if item['analysisCoverage']=='unmatched' else 'covered'
        item['destinations']=[{'name':c.get('name'),'variant':c.get('variant'),'price':c.get('price'),
                               'tier':c.get('reviewTier'),'uncertain':c.get('contextUncertain',False)}
                              for c in candidates if candidate_key(c)==candidate_key(item)]
        item['ocrGap']=item['source']=='bilibili-subtitle' and not any(r['source']=='ocr' and abs(r['time']-item['time'])<=2 and item['name'] in r['text'] for r in records)
        if re.search(r'人均|服务费|总消费|总共|一共|结账|买单|实收|合计|微信支付|收款|付款', item['raw']):
            item.update(verdict='normal-exclusion',reason='原文明示为总额/人均/支付或服务费，不是独立菜品报价')
        elif item['kind']=='unpriced-label' and re.search(r'我|你|他们|这个|那个|然后|觉得|所以|因为|是不是|怎么样|没想到',item['raw']):
            item.update(verdict='insufficient-boundary',reason='独立初筛收录了整句叙述，未定位独立名称边界；保留原文，不计确认遗漏')
        item['decisions'] = [r for r in decisions if r.get('text') == item['raw'] and item['time'] - .01 <= (r.get('time') or 0) <= item['endTime'] + .01]
        item['context'] = [{'text': r['text'], 'time': r['time'], 'source': r['source']} for r in records
                           if r['source'] == 'bilibili-subtitle' and item['time']-12 <= r['time'] <= item['endTime']+8]
        frame_times=data.get('frameTimes',{})
        frames=[{'image':im,'time':t} for im,t in frame_times.items()] if isinstance(frame_times,dict) else frame_times
        item['nearbyFrames'] = [r for r in frames if isinstance(r, dict) and isinstance(r.get('time'),(int,float)) and abs(r['time']-item['time']) <= 1]
        item['reviewWindow'] = [max(0, item['time']-12), min(item['time']+18, item['endTime']+8)]
        if item['decisions'] and all(any(k in str(r.get('reason', '')) for k in ('menu', 'signage', 'comparison')) for r in item['decisions']):
            item.update(verdict='unresolved-context', reason='生产规则认为菜单/比较/背景；独立审计尚未看片，不能据此判为正常排除')
        for finding in findings:
            if finding['name'] == item['name'] and abs(finding['time']-item['time']) <= 2:
                item['humanFinding'] = finding
                verdict=finding['verdict']
                if verdict=='confirmed-omission':
                    verdict='ocr-price-misread' if finding.get('price') is not None and item.get('price') not in (None,finding['price']) else 'confirmed-omission' if item['analysisCoverage']=='unmatched' else 'restored' if item['analysisCoverage']=='covered' else 'field-difference'
                elif verdict=='field-issue' and item['analysisCoverage']=='covered':
                    verdict='field-restored'
                item.update(verdict=verdict,reason=finding['reason'])
        item['reviewPriority']=review_priority(item)
    ordinary = sum(r.get('reviewTier') != 'clue' and not r.get('contextUncertain') for r in candidates)
    stamps = sorted({float(r.get('sourceTime', 0)) for r in candidates if not r.get('contextUncertain')})
    duration = float(data.get('media', {}).get('duration') or data.get('frameCoverage', {}).get('duration') or 0)
    gaps = [[a,b] for a,b in zip([0,*stamps], [*stamps,duration]) if b-a >= 20]
    return {'id': data.get('video', {}).get('id'), 'name':data.get('fields', {}).get('name'),
            'ordinary':ordinary, 'priorityZeroOrdinary':ordinary==0, 'unlinkedIntervals':gaps,
            'visualBlindSpotStatus':'无法自动判定纯画面新菜；长空档需逐段看片，未将无字幕等同无菜',
            'sourceHash':hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            'counts':dict(Counter(r['verdict'] for r in episodes)),
            'priorityReviewCount':sum(r['reviewPriority']>=2 for r in episodes), 'items':episodes}


def run(root, output, analysis_dir=None, findings_file=None, ids=None):
    root, output = Path(root), Path(output); output.mkdir(parents=True,exist_ok=True)
    formal = read(root/'data/restaurants.json', [])
    progress = read(root/'data/dish-review-progress.json', {})
    findings = read(Path(findings_file), []) if findings_file else []
    rows=[]
    for restaurant in formal:
        vid=restaurant['sourceVideoId']
        if progress.get(vid,{}).get('state')=='completed' or ids is not None and vid not in ids:
            continue
        data=read(Path(analysis_dir or root/'analysis-results')/(vid+'.json'), {})
        if not data.get('analysisComplete') or not data.get('frameCoverage',{}).get('complete'):
            continue
        row=audit_store(data,restaurant.get('dishes',[]),[r for r in findings if r['id']==vid])
        row['id'],row['name']=vid,restaurant['name']; rows.append(row)
        (output/(vid+'.json')).write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding='utf-8')
    summary={'stores':len(rows),'zeroOrdinary':sum(r['ordinary']==0 for r in rows),
             'priorityReviewCount':sum(r['priorityReviewCount'] for r in rows),
             'counts':dict(sum((Counter(r['counts']) for r in rows),Counter())),
             'rows':[{k:v for k,v in r.items() if k!='items'} for r in rows]}
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# 已扫描店铺独立漏菜初筛','', '逐条原图、时间、原始框、上下文和生产决策见同目录各BV文件。未看片的疑点明确为待查，不代表确认漏菜。纯画面盲区仍需人工看片。','',
           '|店铺|普通候选|精确覆盖|确认遗漏/恢复片段|重点复查片段|其他原文待查（非漏菜数）|','|---|---:|---:|---:|---:|---:|']
    for r in rows:
        c=r['counts']; lines.append(f"|{r['name']} {r['id']}|{r['ordinary']}|{c.get('covered',0)}|{c.get('confirmed-omission',0)}/{c.get('restored',0)}|{r['priorityReviewCount']}|{sum(v for k,v in c.items() if k.startswith('unresolved'))}|")
    priorities=[{'id':r['id'],'store':r['name'],**item} for r in rows for item in r['items'] if item['reviewPriority']>=2]
    priorities.sort(key=lambda x:(not next(r for r in rows if r['id']==x['id'])['priorityZeroOrdinary'],-x['reviewPriority'],x['id'],x['time']))
    (output/'priority-review.json').write_text(json.dumps(priorities,ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'逐店漏菜报告.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);p.add_argument('--analysis-dir');p.add_argument('--findings');a=p.parse_args()
    s=run(Path(__file__).resolve().parent,a.output,a.analysis_dir,a.findings)
    print(json.dumps({k:v for k,v in s.items() if k!='rows'},ensure_ascii=False))
