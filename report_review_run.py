"""Read-only evaluation and generated coverage artifacts for reviewed examples."""
import hashlib
import json
from pathlib import Path
from review_progress import SEEDS, read
from dish_context import requires_context_refresh

def main():
    root=Path(__file__).resolve().parent
    restaurants=json.loads((root/'data/restaurants.json').read_text(encoding='utf-8-sig'))
    samples=[]
    coverage=[]
    for row in restaurants:
        vid=row['sourceVideoId']
        p=root/'analysis-results'/(vid+'.json')
        analysis=json.loads(p.read_text(encoding='utf-8-sig')) if p.exists() else {}
        candidates=analysis.get('dishCandidates',[])
        if vid in SEEDS:
            for dish in row.get('dishes',[]):
                match=next((c for c in candidates if c['name']==dish['name']),{})
                samples.append({'videoId':vid,'human':dish,'matched':bool(match),'candidatePrice':match.get('price'),
                                'sampleEvidence':match.get('nameEvidence',''),'samplePriceEvidence':match.get('priceEvidence',''),
                                'sampleEvidenceTime':match.get('sourceTime'),'originalPreserved':True})
            continue
        ready=any(v in analysis.get('analysisVersion','') for v in ('v56', 'v57', 'v58')) and analysis.get('analysisComplete')
        coverage.append({'id':vid,'name':row['name'],'state':'已生成待核对结果' if ready else '需补证据',
                         'contextRefreshRequired':bool(ready and requires_context_refresh(analysis)),
                         'recommended':sum(bool(c.get('recommended')) for c in candidates) if ready else 0,
                         'version':analysis.get('analysisVersion',''),'error':analysis.get('warnings',[])[:2]})
    report={'samples':samples,'coverage':coverage,'contextRefreshCount':sum(r['contextRefreshRequired'] for r in coverage),'reviewCounts':{'completed':sum(r.get('state')=='completed' for r in read(root).values())},
            'formalHashes':{f:hashlib.sha256((root/'data'/f).read_bytes()).hexdigest() for f in ('restaurants.json','confirmed-restaurants.json')}}
    (root/'work/reviewed-patterns-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'samples':len(samples),'matches':sum(s['matched'] for s in samples),'coverage':len(coverage),'ready':sum(r['state']=='已生成待核对结果' for r in coverage),'contextRefresh':report['contextRefreshCount'],'hashes':report['formalHashes']}))

if __name__=='__main__': main()
