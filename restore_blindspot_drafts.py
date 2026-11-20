"""Restore explicitly image-reviewed omissions only; keep original cache version.

No production rule whitelist is introduced. Reviewer findings are a dated audit
overlay, with original source hash, source frames and before/after receipt.
"""
import copy
import hashlib
import json
from pathlib import Path

from audit_blindspots import read, write, digest, local, finite, protect
from audit_dish_recall import candidate_key, raw_records, canonical
from apply_recall_evaluation import apply
from video_analyzer import analysis_fingerprint


def candidate(data, appearance, root, video_id):
    name=appearance['name'];stamp=appearance['sourceTime'];raw=appearance['raw']
    if not name or name not in raw or not finite(stamp):
        raise ValueError('literal name and valid evidence time required')
    working=data
    reading=appearance.get('auditedTranscription')
    if reading:
        image=reading.get('image','');actual=data.get('frameTimes',{}).get(image)
        if (f'/{video_id}/' not in image or not finite(actual) or not finite(reading.get('time'))
                or abs(actual-reading['time'])>.02 or abs(stamp-actual)>.02
                or reading.get('text')!=raw or not reading.get('reviewer') or not reading.get('readAt')
                or digest(local(root,image))!=reading.get('imageHash')):
            raise ValueError('visual transcription needs exact same-video PTS, image digest, reviewer and literal text')
        working={**data,'auditCaptionReadings':[*data.get('auditCaptionReadings',[]),reading]}
    records=[r for r in raw_records(working) if finite(r.get('time')) and abs(r['time']-stamp)<.02 and r['text']==raw]
    if not records:
        raise ValueError('reviewed name must retain an exact original timed source')
    source=records[0]
    source_phase=appearance.get('sourcePhase','presentation')
    if source_phase not in ('order','presentation','tasting','summary'):
        raise ValueError('invalid reviewed name evidence phase')
    timeline=list(raw_records(data))
    price_source=''
    price=appearance.get('price');price_raw=appearance.get('priceEvidence','');price_time=appearance.get('priceTime')
    price_status=appearance.get('priceStatus','known' if price is not None else 'unknown')
    if price_status not in ('known','unknown','conflict') or (price_status=='known') != (price is not None):
        raise ValueError('reviewed draft price status and numeric value disagree')
    price_observations=[]
    for quote in appearance.get('priceObservations',[]):
        if not finite(quote.get('price')) or quote['price']<0 or not finite(quote.get('time')):
            raise ValueError('invalid reviewed price observation')
        matches=[r for r in timeline if r['text']==quote.get('evidence') and finite(r.get('time')) and abs(r['time']-quote['time'])<.02]
        if not matches:raise ValueError('price observation must retain its original timed text')
        price_observations.append(dict(quote,source=matches[0]['source']))
    if price_status=='conflict':
        if len({q['price'] for q in price_observations})<2:
            raise ValueError('conflict needs at least two distinct original quotes')
        price_raw='；'.join(q['evidence'] for q in price_observations);price_time=None
    foreign_quote_only = price_status == 'unknown' and any(
        q.get('currency') not in (None, '', 'CNY', 'RMB') for q in price_observations)
    if foreign_quote_only:
        # The current numeric publish field is CNY. Keep independently timed
        # original-currency quotes without violating the unknown-price API
        # contract or silently converting them into a CNY price.
        price_raw = ''
        price_time = None
    if price is not None:
        if not finite(price) or price<0 or not price_raw or not finite(price_time):
            raise ValueError('price needs original quote and independent time')
        price_records=[r for r in raw_records(data) if r['text']==price_raw and finite(r.get('time')) and abs(r['time']-price_time)<.02]
        if not price_records:
            raise ValueError('price evidence missing in original timeline')
        price_source=price_records[0]['source']
    image=appearance.get('recommendedImage','')
    frames=data.get('frameTimes',{})
    images=[]
    for value in appearance['images']:
        if f'/{video_id}/' not in value or not local(root,value).is_file() or value not in frames:
            raise ValueError('same-video frame with actual PTS required')
        from PIL import Image
        with Image.open(local(root,value)) as im:im.verify()
        if not appearance.get('contextOnlyImage'):
            images.append({'image':value,'time':frames[value],'phase':'presentation','relation':'audit-reviewed-original-frame',
                           'status':'needs-human-review','kind':'detail-candidate'})
    if image and image not in [r['image'] for r in images]:
        raise ValueError('recommended image is not reviewed')
    span=[raw.index(name),raw.index(name)+len(name)]
    key=hashlib.sha256(f'blindspot:{video_id}:{name}:{stamp}'.encode()).hexdigest()[:20]
    return {'name':name,'baseName':name,'variant':appearance.get('variant',''),'candidateId':key,
        'dedupKey':name+'|'+appearance.get('variant',''),'kind':'dish','description':'',
        'price':price,'priceStatus':price_status,'priceConflict':price_status=='conflict',
        'priceObservations':price_observations,'priceUnit':appearance.get('priceUnit',''),
        'quantity':appearance.get('quantity'),'quantityUnit':appearance.get('quantityUnit',''),
        'priceEvidence':price_raw,'priceTime':price_time,'priceSource':price_source,
        'nameEvidence':raw,'nameSpan':span,'nameEvidenceTime':stamp,'sourceTime':stamp,'evidence':[raw],
        'evidenceSource':source['source'],'confidence':source['source'],'reviewTier':'clue',
        'reviewReasons':['independent-visual-recall-restoration','name-confirmed-publication-still-requires-human-review']+(['reviewed-price-conflict'] if price_status=='conflict' else [])+(['original-currency-quote-no-cny-conversion'] if foreign_quote_only else []),
        'selected':False,'recommended':False,'autoSelectable':False,'contextUncertain':False,
        'image':image,'imageTime':frames.get(image),'imageCandidates':images[:6],
        'observations':[{'name':name,'text':raw,'source':source['source'],'time':stamp,'image':source.get('image',''),
                          'nameSpan':span,'phase':source_phase,'evidenceRole':'caption','mentionRole':'current',
                          'box':source.get('box'),'score':source.get('score')}],
        'evidenceCheck':{'nameVerbatim':True,'priceConsistent':price_status!='conflict','imageNeedsHumanReview':True},
        'imageSelection':{'status':'needs-presentation' if appearance.get('contextOnlyImage') else 'audit-reviewed-needs-user-confirmation' if image else 'needs-human-selection',
                          'manualReviewRequired':True,'reason':appearance['reason']},
        'auditRecovery':{'version':'blindspot-ledger-1','reason':appearance['reason'],'sourceTime':stamp,
                         'scope':'one-dish-only-not-whole-store-acceptance'}}


def prepare(root, audit, output, video_ids):
    root,audit,output=Path(root).resolve(),Path(audit).resolve(),Path(output).resolve()
    if not 0<len(video_ids)<=3 or output.exists():
        raise ValueError('new output and batch size 1..3 required')
    progress=read(root/'data/dish-review-progress.json',{});baseline=protect(root)
    report={'complete':False,'fingerprint':analysis_fingerprint(root),'rows':[],'mode':'reviewed-blindspot-overlay'}
    prepared=[]
    for vid in video_ids:
        if progress.get(vid,{}).get('state')=='completed':raise ValueError('completed store protected')
        ledger=read(audit/'stores'/f'{vid}.json');source=root/'analysis-results'/f'{vid}.json'
        if digest(source)!=ledger['sourceHash']:raise ValueError('source changed since audit')
        data=read(source);result=copy.deepcopy(data);changes=[]
        for finding in ledger['appearances']:
            retire=finding.get('retireCandidateName')
            if retire:
                if finding.get('verdict')!='normal-exclusion' or finding.get('role') not in ('context','menu','comparison','ingredient'):
                    raise ValueError('draft exclusion needs a reviewed contextual reason')
                old=[r for r in result['dishCandidates'] if r['name']==retire]
                if len(old)!=1 or not finding.get('reason') or not finding.get('images'):
                    raise ValueError('draft exclusion must identify one exact row and reviewed evidence')
                for image in finding['images']:
                    if f'/{vid}/' not in image or image not in data.get('frameTimes',{}) or not local(root,image).is_file():
                        raise ValueError('draft exclusion requires same-video original frames')
                result['dishCandidates'].remove(old[0])
                result.setdefault('auditExcludedCandidates',[]).append({'previousRecord':old[0],
                    'reason':finding['reason'],'start':finding['start'],'end':finding['end'],'images':finding['images']})
                result.setdefault('filteredMentions',[]).append({'text':retire,'time':finding['start'],
                    'image':finding['images'][0],'reason':'audit-reviewed-exclusion: '+finding['reason']})
                changes.append({'name':retire,'previousName':retire,'changeType':'exclusion'})
                continue
            if finding.get('verdict') not in ('confirmed-omission','name-correction','field-issue'):
                continue
            replaces=finding.get('replaces')
            replace_ids=finding.get('replaceCandidateIds',[])
            replace_hashes=finding.get('replaceRecordHashes',[])
            if finding.get('verdict')=='field-issue' and not replaces and not replace_ids and not replace_hashes:
                continue  # Diagnostic only until one exact original row is identified.
            item=candidate(data,finding,root,vid)
            if finding.get('auditedTranscription'):
                reading=finding['auditedTranscription']
                readings=result.setdefault('auditCaptionReadings',[])
                if reading not in readings:readings.append(reading)
            exact=[r for r in result['dishCandidates'] if candidate_key(r)==candidate_key(item)]
            if exact and not replaces and not replace_ids and not replace_hashes:
                continue
            other_exact=[r for r in exact if r['name']!=replaces]
            if other_exact and replaces and replaces!=item['name'] and not replace_ids and not replace_hashes:
                raise ValueError('rename collides with an existing exact target; explicit reviewed candidate IDs required')
            if replace_hashes:
                if len(replace_hashes)!=len(set(replace_hashes)) or not finding.get('replaceCandidatesReason'):
                    raise ValueError('record consolidation needs distinct exact hashes and explicit review')
                def record_hash(row):
                    return hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                old=[r for r in result['dishCandidates'] if record_hash(r) in replace_hashes]
                if len(old)!=len(replace_hashes):raise ValueError('reviewed record hashes do not identify unique rows')
                for prior in old:result['dishCandidates'].remove(prior)
                item['auditRecovery']['previousRecords']=old
                item['auditRecovery']['replaceCandidatesReason']=finding['replaceCandidatesReason']
            elif replace_ids:
                if len(replace_ids)!=len(set(replace_ids)) or not finding.get('replaceCandidatesReason'):
                    raise ValueError('exact ID consolidation requires distinct IDs and explicit review reason')
                old=[r for r in result['dishCandidates'] if r.get('candidateId') in replace_ids]
                if len(old)!=len(replace_ids):raise ValueError('reviewed candidate IDs do not identify unique rows')
                for prior in old:result['dishCandidates'].remove(prior)
                item['auditRecovery']['previousRecords']=old
                item['auditRecovery']['replaceCandidatesReason']=finding['replaceCandidatesReason']
            elif replaces:
                old=[r for r in result['dishCandidates'] if r['name']==replaces]
                if len(old)!=1:raise ValueError('rename must identify one original record')
                result['dishCandidates'].remove(old[0]);item['auditRecovery']['previousRecord']=old[0]
            # Only exact, explicitly reviewed component/alias rows may be folded in.
            # Keep each original row in the recovery archive; never fuzzy-merge names.
            retired=[]
            for name in finding.get('supersedes',[]):
                if name==item['name'] or not finding.get('supersedesReason'):
                    raise ValueError('reviewed component merge needs distinct exact names and a reason')
                old=[r for r in result['dishCandidates'] if r['name']==name]
                if len(old)!=1:raise ValueError('component merge must identify exactly one original record')
                result['dishCandidates'].remove(old[0]);retired.append(old[0])
            if retired:
                item['auditRecovery']['supersededRecords']=retired
                item['auditRecovery']['supersedesReason']=finding['supersedesReason']
            result['dishCandidates'].append(item)
            changes.append({'name':item['name'],'price':item['price'],'sourceTime':item['sourceTime'],
                            'imageTime':item['imageTime'],'previousName':replaces,
                            'supersededNames':[r['name'] for r in retired],
                            'changeType': 'field-correction' if replaces==item['name'] else 'name-correction' if replaces else 'omission'})
        for row in result['dishCandidates']:row['selected']=False
        result['dishCandidates'].sort(key=lambda r:r.get('sourceTime') or 0)
        result['analysisRevision']=hashlib.sha256(json.dumps(result['dishCandidates'],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        # Do NOT upgrade the old analysisVersion: unreviewed old candidates remain stale.
        result['analysisFingerprint']=report['fingerprint']
        result['blindspotAudit']={'sourceHash':digest(source),'ledger':str(audit.relative_to(root)),
                                 'changes':changes,'storeReviewStatus':ledger['reviewStatus'],
                                 'originalAnalysisVersion':data.get('analysisVersion'),'allCandidatesReextracted':False}
        report['rows'].append({'id':vid,'sourceFileHash':digest(source),'changes':changes})
        prepared.append((vid,result))
    output.mkdir(parents=True)
    for vid,result in prepared:write(output/f'{vid}.json',result)
    report['complete']=True;write(output/'report.json',report)
    if baseline!=protect(root):raise ValueError('protected files changed')
    return report


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--audit',required=True);p.add_argument('--output',required=True);p.add_argument('--ids',nargs='+',required=True);p.add_argument('--apply',action='store_true');a=p.parse_args()
    root=Path(__file__).resolve().parent
    report=prepare(root,a.audit,a.output,a.ids)
    if a.apply:write(Path(a.output)/'application.json',apply(root,a.output,a.ids))
    print(json.dumps(report,ensure_ascii=True))
