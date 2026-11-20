import unittest
from overall_review_sources import select_source
class ReviewSourceTests(unittest.TestCase):
 def test_translated_aligned_track_never_becomes_original(self):
  v='BV14J4m1479M';speech=[{'start':0,'end':2,'text':'这家店总体还不错'}];d={'subtitle':{'status':'ok','usableForDishes':True,'language':'العربية','sourceVideoId':v,'cues':[{'text':'هذا المطعم جيد جدا'}]},'transcript':{'segments':speech}}
  self.assertEqual(select_source(d,v)['records'],speech)
  d['subtitle'].update(language='中文',cues=[{'text':'This restaurant is very good'}]);self.assertEqual(select_source(d,v)['kind'],'speech')
 def test_chinese_but_unaligned_or_other_video_rejected(self):
  v='BV14J4m1479M';d={'subtitle':{'status':'unverified','usableForDishes':False,'language':'中文','cues':[{'text':'敲重点加微信导流'}]},'transcript':{'segments':[{'text':'这家餐厅值得来'}]}}
  self.assertEqual(select_source(d,v)['kind'],'speech');d['subtitle'].update(status='ok',usableForDishes=True,sourceVideoId='BV1nCULYzEcr');self.assertEqual(select_source(d,v)['kind'],'speech')
 def test_valid_chinese_preferred_and_missing_is_explicit(self):
  v='BV14J4m1479M';d={'subtitle':{'status':'ok','usableForDishes':True,'language':'中文','sourceVideoId':v,'cues':[{'text':'这家餐厅值得排队'}]}}
  self.assertEqual(select_source(d,v)['kind'],'subtitle');self.assertEqual(select_source({},v)['kind'],'missing')
