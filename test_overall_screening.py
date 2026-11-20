import contextlib,copy,importlib.util,io,json,tempfile,unittest
from pathlib import Path
SCRIPT=Path(__file__).parent/'work/overall-review-screening-20261101/apply_screening.py'
class ScreeningApplicationTests(unittest.TestCase):
 def test_applies_only_source_spans_and_preserves_human_edits(self):
  spec=importlib.util.spec_from_file_location('screening_apply',SCRIPT);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder);w=root/'work';(root/'data').mkdir();(w/'backup/data').mkdir(parents=True)
   ids=['BV'+str(i).zfill(10) for i in range(150)]
   sources=[{'videoId':bv,'name':'测试','source':'original-test','duration':30,'records':[{'start':0,'end':2,'text':'报账100'},{'start':10,'end':12,'text':'这家店不错'},{'start':12,'end':15,'text':'但是不值得排队'},{'start':20,'end':22,'text':'广告'}]} for bv in ids]
   decisions=[{'videoId':bv,'selectedRuns':[[1,2]],'decision':'screened-summary','reason':'整店结论及限定条件','uncertainty':[]} for bv in ids]
   original={'schemaVersion':1,'records':{bv:{'version':0,'status':'needs-verification','segments':[],'candidates':[{'text':'旧定位材料'}],'customMetadata':7} for bv in ids},'legacyReviews':{'preserve':True}}
   for name,value in [('sources.json',sources),('backup/data/store-overall-reviews.json',original),('main-six-screened.json',decisions[:6]),('batch-1-screened.json',decisions[6:54]),('batch-2-screened.json',decisions[54:102]),('batch-3-screened.json',decisions[102:])]:
    (w/name).write_text(json.dumps(value),encoding='utf-8')
   (w/'baseline.json').write_text('{}')
   current=copy.deepcopy(original);current['records'][ids[0]]['version']=1;current['records'][ids[0]]['segments']=[{'user':'保留'}]
   source=root/'data/store-overall-reviews.json';source.write_text(json.dumps(current),encoding='utf-8');m.ROOT=root;m.W=w
   # A malformed selection cannot partially write records.
   bad=copy.deepcopy(decisions[:6]);bad[1]['selectedRuns']=[[0,2]];(w/'main-six-screened.json').write_text(json.dumps(bad));before=source.read_bytes()
   with self.assertRaises(AssertionError):m.main()
   self.assertEqual(before,source.read_bytes());(w/'main-six-screened.json').write_text(json.dumps(decisions[:6]))
   with contextlib.redirect_stdout(io.StringIO()):m.main()
   saved=json.loads(source.read_text());self.assertEqual(saved['records'][ids[0]],current['records'][ids[0]]);r=saved['records'][ids[1]]
   self.assertEqual([x['text'] for x in r['candidates'][0]['sentences']],['这家店不错','但是不值得排队']);self.assertEqual(r['customMetadata'],7);self.assertEqual(r['rawCandidates'],original['records'][ids[1]]['candidates']);self.assertFalse(r['screening']['originalAudioVerified']);self.assertEqual(saved['legacyReviews'],original['legacyReviews']);self.assertEqual(r['status'],'needs-verification');self.assertEqual(r['segments'],[])
   # A repeat run sees changed versions and must not overwrite them.
   before=source.read_bytes()
   with contextlib.redirect_stdout(io.StringIO()):m.main()
   self.assertEqual(json.loads(before),json.loads(source.read_bytes()))
