"""Offline shadow evaluation. Never changes source caches or published records."""
import hashlib
import json
from pathlib import Path
from datetime import datetime
from analysis_jobs import AnalysisJobManager
from refresh_image_quality import derive, counts
from video_analyzer import ANALYSIS_VERSION, analysis_fingerprint


def main(output=None):
    root=Path(__file__).resolve().parent
    out=Path(output) if output else root/'work'/('recall-evaluation-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    out.mkdir(parents=True,exist_ok=False)
    formal=json.loads((root/'data/restaurants.json').read_text('utf-8-sig'))
    progress=json.loads((root/'data/dish-review-progress.json').read_text('utf-8-sig'))
    report={'complete':False,'version':ANALYSIS_VERSION,'fingerprint':analysis_fingerprint(root),'rows':[],'humanSamples':[]}
    for store in formal:
        vid=store['sourceVideoId'];path=root/'analysis-results'/(vid+'.json')
        if not path.is_file():continue
        data=json.loads(path.read_text('utf-8-sig'))
        if not data.get('analysisComplete') or not data.get('frameCoverage',{}).get('complete'):continue
        cache=root/'analysis-work'/vid/'frame-visual-scores.json'
        profiles=json.loads(cache.read_text('utf-8-sig')).get('frames',{}) if cache.is_file() else {}
        result=derive(data,vid,profiles)
        result.update(analysisVersion=ANALYSIS_VERSION,analysisFingerprint=report['fingerprint'],
                      refreshMode='recall-shadow-reextraction',qualityRefreshedAt=datetime.now().isoformat())
        result['analysisRevision']=hashlib.sha256(json.dumps({'fingerprint':report['fingerprint'],'candidates':result['dishCandidates']},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        AnalysisJobManager._write(out/(vid+'.json'),result)
        before={c.get('dedupKey',c['name']):c for c in data['dishCandidates']};after={c.get('dedupKey',c['name']):c for c in result['dishCandidates']}
        def simple(c):return {k:c.get(k) for k in ('name','baseName','variant','price','priceStatus','reviewTier','contextUncertain','sourceTime','image','nameEvidence','nameSpan','selected')}
        row={'id':vid,'name':store['name'],'before':counts(data),'after':counts(result),
             'added':[simple(c) for k,c in after.items() if k not in before],
             'removed':[simple(c) for k,c in before.items() if k not in after],
             'changed':[{'before':simple(before[k]),'after':simple(c)} for k,c in after.items() if k in before and simple(before[k])!=simple(c)],
             'sourceFileHash':hashlib.sha256(path.read_bytes()).hexdigest()}
        if progress.get(vid,{}).get('state')=='completed':
            row['matches']=[{'name':c['name'],'price':c.get('price'),'matched':any(a['name']==c['name'] and a.get('price')==c.get('price') for a in result['dishCandidates'])} for c in store.get('dishes',[])]
            report['humanSamples'].append(row)
        else:report['rows'].append(row)
        AnalysisJobManager._write(out/'report.json',report)
        print(json.dumps({'id':vid,'added':len(row['added']),'removed':len(row['removed']),'counts':row['after']},ensure_ascii=True),flush=True)
    report['complete']=True
    AnalysisJobManager._write(out/'report.json',report)
    print('EVALUATION COMPLETE',len(report['rows']),str(out),flush=True)


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--output');args=p.parse_args();main(args.output)
