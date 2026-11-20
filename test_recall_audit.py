import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import audit_dish_recall as audit
import dish_evidence as evidence
from dish_context import classify


class RecallTests(unittest.TestCase):
    def extract(self, text):
        return evidence.extract_dish_evidence([dict(text=text,time=91,source='ocr',image='fixture.jpg')])['candidates']

    def test_atypical_labels_use_structure_not_four_name_whitelist(self):
        for name, price in [('四喜烤麸',28),('八宝辣酱',48),('佛跳墙',398),('传统回民夹沙',59),('玉带献宝',49),('老爷家的手抓饭',39),('乾坤和合',79)]:
            with self.subTest(name=name):
                item=self.extract(name+str(price))[0]
                self.assertEqual((item['baseName'],item['price']),(name,price))
                self.assertFalse(item['selected'])

    def test_unpriced_unknown_and_long_names_stay_unselected_clues(self):
        for name in ['乾坤和合','老爷家的手抓饭','祖传手艺制作的传统回民夹沙配独家酱汁']:
            item=self.extract(name)[0]
            self.assertEqual(item['baseName'],name)
            self.assertEqual(item['reviewTier'],'clue')
            self.assertFalse(item['selected'])
            self.assertIsNone(item['price'])

    def test_function_characters_inside_complete_names_are_not_global_bans(self):
        for name in ['魔都帝王蟹面','鱼我所欲','忘不了鱼','老爷家的手抓饭']:
            with self.subTest(name=name):
                self.assertEqual(self.extract(name)[0]['baseName'],name)

    def test_ingredient_can_be_explicit_order_or_presentation_not_description(self):
        self.assertEqual(self.extract('这是豆腐')[0]['baseName'],'豆腐')
        self.assertEqual(self.extract('点了一份牛肉')[0]['baseName'],'牛肉')
        self.assertEqual(self.extract('里面放了牛肉'),[])

    def test_unit_price_and_decimal_end_comparison_window(self):
        for text,name,price in [('皮皮虾九块九一只','皮皮虾',9.9),('古法坛肉27块6','古法坛肉',27.6)]:
            self.assertEqual(self.extract(text)[0]['price'],price)
            rows=classify([dict(source='bilibili-subtitle',time=1,text='我朋友上次吃这什么糖'),dict(source='ocr',time=10,text=text)])
            self.assertEqual(rows[-1]['mentionRole'],'current')

    def test_terminal_validation_does_not_reinvoke_food_extractor(self):
        item=self.extract('佛跳墙398')[0]
        with patch.object(evidence,'observation',side_effect=AssertionError('not allowed')):
            self.assertEqual(evidence.self_check_candidates([item])[0][0]['baseName'],'佛跳墙')
            truncated=copy.deepcopy(item);truncated.update(baseName='佛跳',name='佛跳')
            self.assertEqual(evidence.self_check_candidates([truncated])[0],[])

    def test_currency_icon_digit_outlier_needs_independent_clear_frames(self):
        rows=[dict(text='佛跳墙398',time=t,source='ocr',score=.99,image=f'{t}.jpg') for t in (33.5,34,34.5)]
        rows += [dict(text='佛跳墙3986',time=34.2,source='ocr',score=.889,image='bad.jpg')]
        item=evidence.extract_dish_evidence(rows)['candidates'][0]
        self.assertEqual(item['price'],398)
        self.assertEqual(item['priceOcrOutliers'][0]['price'],3986)
        rows[-1]['score']=.99
        self.assertEqual(evidence.extract_dish_evidence(rows)['candidates'][0]['priceStatus'],'conflict')

    def test_clause_split_does_not_destroy_size_quote_and_preserves_earlier_judgement(self):
        self.assertEqual(self.extract('拌面，我这小份的四块')[0]['price'],4)
        self.assertEqual(self.extract('味道不错，佛跳墙398')[0]['baseName'],'佛跳墙')

    def test_quantity_does_not_become_audit_price_and_detached_size_is_scoped(self):
        self.assertEqual(audit.discover(dict(text='葱油面2碗16',time=1,source='ocr'))['price'],16)
        data={'ocr':{'items':[{'time':49.5,'subtitleLines':[{'text':'拌面'}]}, {'time':50,'subtitleLines':[{'text':'我这小份的4块钱啊'}]}]}}
        _,labels=audit.discovered_records(data)
        self.assertTrue(any(l['name']=='拌面' and l['variant']=='小份' and l['price']==4 for l in labels))

    def test_nineteen_frozen_human_samples_leave_one_out(self):
        import json
        path=Path(__file__).parent/'data/test-fixtures/recall-human-labels.json'
        cases=json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(len(cases),19)
        for case in cases:
            label=case['label'];candidates=case['allCandidates']
            self.assertNotEqual(audit.compare(label,candidates)['coverage'],'unmatched',case['dish'])
            remaining=[c for c in candidates if audit.candidate_key(c)!=audit.candidate_key(label)]
            self.assertEqual(audit.compare(label,remaining)['coverage'],'unmatched',case['dish'])

    def test_audit_is_independent_and_exact_not_substring(self):
        with patch.object(evidence,'observation',side_effect=AssertionError('not allowed')):
            label=audit.discover(dict(text='四喜烤麸28',time=91,source='ocr',box=[[0,0],[10,0],[10,5],[0,5]]))
        self.assertEqual(label['name'],'四喜烤麸')
        self.assertEqual(audit.compare(label,[dict(name='烤麸',price=28)])['coverage'],'unmatched')
        self.assertEqual(audit.compare(label,[dict(name='四喜烤麸',variant='小份',price=28)])['coverage'],'unmatched')
        self.assertEqual(audit.compare(label,[dict(name='四喜烤麸',price=28)])['coverage'],'covered')

    def test_leave_one_out_audit_finds_missing_manual_dish(self):
        data={'ocr':{'items':[{'time':91,'image':'x.jpg','subtitleLines':[{'text':'四喜烤麸28'}]}]},
              'dishCandidates':[{'name':'四喜烤麸','price':28}]}
        self.assertEqual(audit.audit_store(data)['items'][0]['coverage'],'covered')
        data['dishCandidates']=[]
        self.assertEqual(audit.audit_store(data)['items'][0]['coverage'],'unmatched')

    def test_user_pause_prevents_requests_or_progress_overwrite(self):
        import run_missing_dish_batches as batch
        with tempfile.TemporaryDirectory() as folder:
            pause=Path(folder)/'pause.json';pause.write_text('{}')
            with patch.object(batch,'USER_PAUSE',pause),patch.object(batch,'STOP',Path(folder)/'stop'),patch.object(batch,'request',side_effect=AssertionError('no task')):
                batch.main()

    def test_shadow_application_guards_before_writing_and_preserves_formal(self):
        import json,hashlib
        from apply_recall_evaluation import apply
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);ev=root/'evaluation';ev.mkdir();(root/'data').mkdir();(root/'analysis-results').mkdir()
            official=root/'data/restaurants.json';official.write_text('[{"unchanged": true}]')
            source=root/'analysis-results/BV123.json';source.write_text('{"old":true}')
            data={'analysisFingerprint':'fp','dishCandidates':[{'name':'四喜烤麸','selected':False,'imageCandidates':[]}]}
            (ev/'BV123.json').write_text(json.dumps(data))
            report={'complete':False,'fingerprint':'fp','rows':[{'id':'BV123','sourceFileHash':hashlib.sha256(source.read_bytes()).hexdigest()}]}
            (ev/'report.json').write_text(json.dumps(report));before=source.read_bytes()
            with patch('apply_recall_evaluation.analysis_fingerprint',return_value='fp'):
                with self.assertRaisesRegex(ValueError,'尚未完整'):apply(root,ev,['BV123'])
                self.assertEqual(source.read_bytes(),before)
                report['complete']=True;(ev/'report.json').write_text(json.dumps(report))
                (root/'data/dish-review-progress.json').write_text(json.dumps({'BV123':{'state':'completed'}}))
                with self.assertRaisesRegex(ValueError,'人工完成'):apply(root,ev,['BV123'])
                (root/'data/dish-review-progress.json').write_text('{}')
                receipt=apply(root,ev,['BV123'])
                self.assertEqual((Path(receipt['backup'])/'BV123.json').read_bytes(),before)
                self.assertEqual(json.loads(source.read_text(encoding='utf-8'))['dishCandidates'][0]['name'],'四喜烤麸')
                with self.assertRaisesRegex(ValueError,'源草稿发生变化'):apply(root,ev,['BV123'])
            self.assertEqual(official.read_text(),'[{"unchanged": true}]')


if __name__=='__main__': unittest.main()
