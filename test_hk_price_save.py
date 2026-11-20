import json,unittest,tempfile,shutil
from pathlib import Path
from unittest.mock import patch
from PIL import Image
import server
class HongKongPrices(unittest.TestCase):
 def test_currency_merge_preserves_both_observations(self):
  c={'name':'肉','price':10,'priceCurrency':'CNY','priceEvidence':'肉10','priceTime':1,'priceStatus':'known','priceObservations':[{'price':12,'currency':'HKD','evidence':'肉12港币','time':1}]}
  h={**c,'price':12,'priceCurrency':'HKD','priceEvidence':'肉12港币'}
  rows,n=server._merge_reviewed_dishes([c,h]);self.assertEqual(len(rows),2);self.assertEqual(rows[0]['price'],10);self.assertTrue(any(q['currency']=='HKD' for q in rows[0]['priceObservations']))
 def test_save_complete_restart_and_rebuild(self):
  vid='BV14J4m1479M'
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder);(root/'data').mkdir();image=root/'analysis-work'/vid/'frame.jpg';image.parent.mkdir(parents=True);Image.new('RGB',(12,12)).save(image)
   row={'sourceVideoId':vid,'id':'video-'+vid,'name':'临时测试店','province':'香港','city':'香港','address':'临时测试地址','dishes':[]};(root/'data/restaurants.json').write_text(json.dumps([row]));(root/'data/confirmed-restaurants.json').write_text('{}')
   dish={'name':'测试菜','price':126.9,'priceStatus':'known','priceCurrency':'CNY','priceBasis':'video-converted','priceEvidence':'测试菜126.9￥','priceTime':1.25,'evidence':'测试菜126.9￥','sourceTime':1.25,'imageTime':1.5,'image':image.relative_to(root).as_posix(),'priceObservations':[{'price':138,'currency':'HKD','evidence':'测试菜138港币','time':1.1}]}
   class Jobs:
    def active_for_video(self,*args):return None
   with patch.object(server,'ROOT',root),patch.object(server,'job_manager_for',return_value=Jobs()):
    version=server.restaurant_version(row);body={'expectedVersion':version,'dishes':[dish],'completeReview':True,'priceContractVersion':1};code,result=server.update_restaurant_dishes(vid,body);self.assertEqual(code,200,result)
    saved=json.loads((root/'data/restaurants.json').read_text(encoding='utf-8'))[0];self.assertEqual(saved['dishes'][0]['priceCurrency'],'CNY');self.assertTrue(any(q['currency']=='HKD' for q in saved['dishes'][0]['priceObservations']))
    from review_progress import completed
    self.assertTrue(completed(root,vid));self.assertEqual(server.recover_confirmed_dish_updates(),0)
    repeat={'expectedVersion':result['version'],'dishes':saved['dishes'],'completeReview':True,'priceContractVersion':1}
    code,repeated=server.update_restaurant_dishes(vid,repeat);self.assertEqual(code,200,repeated)
    saved2=json.loads((root/'data/restaurants.json').read_text(encoding='utf-8'))[0];self.assertEqual(saved2['dishes'],saved['dishes'])
    import rebuild_verified_data as rebuild
    with patch.object(rebuild,'ROOT',root),patch.object(rebuild,'RESULTS',root/'analysis-results'),patch.object(rebuild,'ADDRESS_FILE',root/'data/address-verifications.json'),patch.object(rebuild,'EXCLUDED_FILE',root/'data/excluded-videos.json'):
     self.assertTrue(rebuild.publishable_dish(saved['dishes'][0],vid))
     built,_,_=rebuild.build();self.assertEqual(built[0]['dishes'],saved['dishes'])
     built2,_,_=rebuild.build();self.assertEqual(built,built2)
    # A failed new contract request changes no formal file or completion state.
    before=(root/'data/restaurants.json').read_bytes();bad={**dish,'priceCurrency':None};code,result=server.update_restaurant_dishes(vid,{**body,'dishes':[bad]});self.assertEqual(code,400);self.assertEqual(before,(root/'data/restaurants.json').read_bytes())
    # HKD survives validation and publication eligibility independently of CNY.
    h={**dish,'price':138,'priceCurrency':'HKD','priceBasis':'video-quoted','priceEvidence':'测试菜138港币'};hrows,errors,_=server.validate_reviewed_dishes(vid,[h]);self.assertFalse(errors);self.assertEqual(hrows[0]['priceCurrency'],'HKD')

 def test_all_twelve_normalized_payloads(self):
  root_original=Path(__file__).resolve().parent
  report=json.loads((root_original/'work/hk-price-save-fix-20261031/price-report.json').read_text(encoding='utf-8'))
  self.assertEqual(len(report),12)
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder)
   with patch.object(server,'ROOT',root):
    for store in report:
     vid=store['id'];data=json.loads((root_original/'analysis-results'/f'{vid}.json').read_text(encoding='utf-8'));payload=[]
     for normalized in store['rows']:
      original=next(c for c in data['dishCandidates'] if c['name']==normalized['name'])
      image=root/'analysis-work'/vid/'test.jpg';image.parent.mkdir(parents=True,exist_ok=True);Image.new('RGB',(12,12)).save(image)
      payload.append({**normalized,'evidence':'；'.join(original['evidence']),'sourceTime':original['sourceTime'],'imageTime':original['imageTime'],'image':image.relative_to(root).as_posix()})
     rows,errors,_=server.validate_reviewed_dishes(vid,payload);self.assertFalse(errors,(store['name'],errors));self.assertEqual(len(rows),len(payload))
