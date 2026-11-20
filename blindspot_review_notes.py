"""Small explicit-review notebook helper; never marks generated sheets as viewed."""
from pathlib import Path
from audit_blindspots import read, write, intervals, record_findings


class Notebook:
    def __init__(self, root, output):
        self.root=Path(root).resolve();self.output=Path(output).resolve();self.notes={}

    def viewed_overview(self, vid):
        ledger=read(self.output/'stores'/f'{vid}.json')
        if (self.output/'findings'/f'{vid}.json').exists():
            raise ValueError('already reviewed; edit the existing notebook explicitly')
        self.notes[vid]={'sourceHash':ledger['sourceHash'],'viewedIntervals':[{
            'start':a,'end':b,'mode':'overview','samplingSeconds':4.5,'reviewer':'Codex visual overview 2026-10-27',
            'evidence':[str((self.output/p).relative_to(self.root)).replace('\\','/') for p in ledger['overviewSheets']]
        } for a,b in intervals(ledger['duration'])],'appearances':[],'resolvedAllOverviewAmbiguities':False}

    def visual(self, vid, start, end, image_time, reason, role='presentation', verdict='unnamed-visual'):
        ledger=read(self.output/'stores'/f'{vid}.json')
        image=min(ledger['frames'],key=lambda f:abs(f['time']-image_time))
        self.notes[vid]['appearances'].append({'start':start,'end':min(end,ledger['duration']),
            'images':[image['image']],'role':role,'verdict':verdict,'reason':reason})

    def named(self, vid, name, start, end, image_time, reason):
        data=read(self.root/'analysis-results'/f'{vid}.json')
        source=next((dict(line,time=f['time'],image=f['image']) for f in data.get('ocr',{}).get('items',[])
                     if start<=f['time']<=end for line in f.get('subtitleLines',[]) if name in line['text']),None)
        if not source:
            self.visual(vid,start,end,image_time,reason+'；现有OCR缺少对应连续完整原文，需原生画面复识别。')
            return False
        ledger=read(self.output/'stores'/f'{vid}.json');image=min(ledger['frames'],key=lambda f:abs(f['time']-image_time))
        covered=any((c.get('baseName') or c.get('name'))==name for c in data.get('dishCandidates',[]))
        self.notes[vid]['appearances'].append({'name':name,'raw':source['text'],'sourceTime':source['time'],
            'start':start,'end':min(end,ledger['duration']),'images':[image['image']],'evidenceImage':source['image'],
            'recommendedImage':image['image'],'role':'presentation','verdict':'covered' if covered else 'needs-context',
            'reason':reason+('；原草稿已有精确同名，但仍需核对归属与图片。' if covered else '；疑似漏名，须密集帧与上下文确认后才能恢复。')})
        return True

    def save(self):
        return record_findings(self.root,self.output,self.notes)
