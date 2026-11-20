import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from refresh_image_quality import refresh


class RefreshTests(unittest.TestCase):
    def test_refresh_reextracts_backs_up_and_protects_completed_and_formal_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'data').mkdir()
            (root/'analysis-results').mkdir()
            restaurants = root/'data/restaurants.json'
            restaurants.write_text(json.dumps([{'sourceVideoId':'BV123'}, {'sourceVideoId':'BV456'}]))
            (root/'data/dish-review-progress.json').write_text(json.dumps({'BV456':{'state':'completed'}}))
            before = restaurants.read_bytes()
            for vid in ('BV123','BV456'):
                image = f'analysis-work/{vid}/dish.jpg'
                (root/image).parent.mkdir(parents=True)
                (root/image).write_bytes(b'fixture')
                data = {'analysisVersion':'old','analysisFingerprint':'old-fp','analysisComplete':True,
                        'frameCoverage':{'complete':True},'screenshots':[image],'frameTimes':{image:10},
                        'ocr':{'items':[{'time':10,'image':image,'subtitleLines':[{'text':'牛肉面25'}]}]},
                        'dishCandidates':[{'name':'old'}]}
                text = json.dumps(data)
                (root/'analysis-results'/(vid+'.json')).write_text(text)
                (root/'analysis-work'/vid/'result.json').write_text(text)
            human_before = (root/'analysis-results/BV456.json').read_bytes()
            with patch('refresh_image_quality.analysis_fingerprint',return_value='new-fp'), patch('refresh_image_quality.LocalFrameScorer') as scorer:
                scorer.return_value.score_frames.return_value = {'analysis-work/BV123/dish.jpg':{'kind':'detail-candidate','faceRatio':0,'sharpness':20}}
                report = refresh(root,'old-fp',apply=True)
                self.assertEqual(report['rows'][0]['state'],'refreshed')
                self.assertTrue((Path(report['backup'])/'BV123.json').is_file())
                self.assertTrue((Path(report['backup'])/'BV123-work.json').is_file())
                saved = json.loads((root/'analysis-results/BV123.json').read_text(encoding='utf-8'))
                self.assertEqual(saved['dishCandidates'][0]['name'],'牛肉面')
                self.assertEqual(saved['dishCandidates'][0]['price'],25)
                again = refresh(root,'old-fp',apply=True)
                self.assertEqual(again['rows'][0]['skipped'],'already-current')
            self.assertEqual(restaurants.read_bytes(),before)
            self.assertEqual((root/'analysis-results/BV456.json').read_bytes(),human_before)

