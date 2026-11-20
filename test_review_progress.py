import tempfile
import unittest
from pathlib import Path
from review_progress import record, read, completed
from dish_quality import apply_quality

class ReviewProgressTests(unittest.TestCase):
    def test_complete_restore_and_idempotency(self):
        with tempfile.TemporaryDirectory() as folder:
            row={'sourceVideoId':'BV123','dishes':[{'name':'牛肉面'}]}
            first=record(folder,row,'completed','abc')
            self.assertTrue(completed(folder,'BV123'))
            self.assertEqual(record(folder,row,'completed','abc'),first)
            self.assertEqual(len(list((Path(folder)/'data/review-samples').glob('*.json'))),1)
            record(folder,row,'pending','abc')
            self.assertFalse(completed(folder,'BV123'))
            self.assertEqual(read(folder)['BV123']['dishVersion'],'abc')

    def test_recommendation_requires_visual_and_price_evidence(self):
        row={'name':'牛肉面','price':25,'observations':[{'source':'ocr','text':'牛肉面25','price':25,'priceEvidence':'牛肉面25','time':1.234,'image':'analysis-work/BV123/a.jpg'}]}
        row.update(imageCandidates=[{'image':'analysis-work/BV123/a.jpg','time':1.234,'inCurrentPresentation':True}], imageSelection={'episodeStart':0,'episodeEnd':3})
        self.assertFalse(apply_quality([dict(row)],'BV123',{})[0]['recommended'])
        result=apply_quality([dict(row)],'BV123',{'analysis-work/BV123/a.jpg':{'kind':'detail-candidate','sharpness':30,'faceRatio':0}})[0]
        self.assertTrue(result['recommended'])
        self.assertEqual(result['imageTime'],1.234)
        row['contextUncertain']=True
        self.assertFalse(apply_quality([row],'BV123',{'analysis-work/BV123/a.jpg':{'kind':'detail-candidate'}})[0]['recommended'])
