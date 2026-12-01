"""Apply reviewed source-index selections only; never publish or replace human edits."""
import copy,hashlib,json,os,tempfile
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
import overall_reviews
W=Path(__file__).parent
def main():
 sources={x['videoId']:x for x in json.loads((W/'sources.json').read_text(encoding='utf-8'))}
 decisions=[]
 for name in ['main-six-screened.json','batch-1-screened.json','batch-2-screened.json','batch-3-screened.json']:
  decisions+=json.loads((W/name).read_text(encoding='utf-8'))
 assert len(decisions)==150 and len({x['videoId'] for x in decisions})==150
 baseline=json.loads((W/'baseline.json').read_text(encoding='utf-8'))
 for name,expected in baseline.items():
  if name.startswith('analysis-results') or name.startswith('analysis-work'):
   assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==expected,('source changed',name)
 source_snapshot=hashlib.sha256((W/'sources.json').read_bytes()).hexdigest()
 oldsource=json.loads((W/'backup/data/store-overall-reviews.json').read_text(encoding='utf-8'))
 report=[]
 with overall_reviews.write_lock(ROOT):
  source=overall_reviews.load_source(ROOT)
  for result in decisions:
   bv=result['videoId'];record=source['records'][bv];original=oldsource['records'][bv]
   if record!=original:
    report.append({'videoId':bv,'applied':False,'reason':'人工或并发修改，保持当前记录'});continue
   src=sources[bv];selected=[]
   for run in result['selectedRuns']:
    assert run and run==sorted(set(run)) and run==list(range(run[0],run[-1]+1)),(bv,run)
    rows=[src['records'][i] for i in run]
    assert all(isinstance(x.get('start'),(int,float)) and isinstance(x.get('end'),(int,float)) and 0<=x['start']<x['end'] and x['start']<src['duration'] and x['end']<=src['duration']+.25 and x.get('text','').strip() for x in rows),bv
    sentences=[{'text':r['text'],'rawText':r['text'],'startTime':r['start'],'endTime':min(r['end'],src['duration']),'sourceVideoId':bv,'evidenceSource':src['source'],'reviewed':False,'evidence':{'sourceVideoId':bv,'source':src['source'],'sourceRecordIndex':i,'originalStartTime':r['start'],'originalEndTime':r['end'],'endClampedToMedia':r['end']>src['duration']}} for i,r in zip(run,rows)]
    selected.append({'sourceVideoId':bv,'startTime':rows[0]['start'],'endTime':sentences[-1]['endTime'],'sentences':sentences,'status':'needs-verification','originalMediaVerified':False,'screening':{'method':'contextual-text-review','reason':result['reason'],'explicitCue':result.get('explicitCue'),'sourceIndices':run,'uncertainty':result.get('uncertainty',[])}})
   record['rawCandidates']=copy.deepcopy(record.get('candidates',[]))
   record['candidates']=selected
   record['screening']={**result,'method':'contextual-text-review','version':'2026-11-01-screening-v1','originalAudioVerified':False,'allSourceTextRead':True,'sourceSnapshotSha256':source_snapshot,'sourceFallbackReason':src.get('fallbackReason','')}
   record['version']+=1
   report.append({'videoId':bv,'name':src['name'],'applied':True,'decision':result['decision'],'selectedSegments':len(selected),'oldContextSegments':len(record['rawCandidates']),'selectedSentences':sum(len(s['sentences']) for s in selected),'reason':result['reason'],'uncertainty':result.get('uncertainty',[]),'ranges':[[c['startTime'],c['endTime']] for c in selected]})
  path=overall_reviews.source_path(ROOT)
  fd,tmp=tempfile.mkstemp(dir=path.parent,suffix='.tmp')
  with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(source,f,ensure_ascii=False,indent=2,allow_nan=False);f.flush();os.fsync(f.fileno())
  os.replace(tmp,path)
 (W/'application-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
 print('applied',sum(x['applied'] for x in report),'segments',sum(x.get('selectedSegments',0) for x in report),'published',0)
if __name__=='__main__':main()
