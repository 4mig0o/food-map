import unittest
import json
import tempfile
import math
from pathlib import Path
from unittest.mock import patch
from dish_context import classify, requires_context_refresh, CONTEXT_RULES_VERSION
from dish_evidence import extract_dish_evidence
from video_analyzer import combine_same_row_ocr


def caption(text, time=1, **extra):
    return dict(text=text, time=time, source="bilibili-subtitle", **extra)


class ContextTests(unittest.TestCase):
    def comparison_screen(self, text='探店币多'):
        return [dict(text=text, source='ocr', time=t, image=f'frame-{t}.jpg', score=.98,
                     frameHeight=1440,box=[[270,834],[542,834],[542,903],[270,903]]) for t in (7,7.5)]

    def test_cc_bi_coin_misreading_does_not_contaminate_later_dishes(self):
        records=[*self.comparison_screen(),caption('看着齁比多',7.34),caption('炸鸡卷',28.5),caption('海鲜面',31.5)]
        rows=classify(records)
        suspect=next(r for r in rows if r['text']=='看着齁比多')
        self.assertEqual(suspect['contextReason'],'subtitle-comparison-conflict')
        self.assertEqual(suspect['text'],'看着齁比多')
        self.assertEqual(len(suspect['contextEvidence']),2)
        self.assertTrue(all(r['mentionRole']=='current' for r in rows if r['text'] in ('炸鸡卷','海鲜面')))
        result=extract_dish_evidence(records)
        self.assertGreater(result['candidateAudit']['comparisonConflicts'],0)
        self.assertTrue(any(d.get('contextEvidence') for d in result['candidateAudit']['decisions'] if d.get('contextTriggerStatus')))

    def test_real_and_split_comparisons_keep_existing_protection(self):
        for text in ('他比福州的鱼丸','这个比多宝鱼便宜','这个比'):
            rows=classify([*self.comparison_screen(),caption(text,7.34),caption('鱼丸',8)])
            self.assertEqual(next(r for r in rows if r['text']==text)['mentionRole'],'comparison')
        rows=classify([*self.comparison_screen('这个比多'),caption('这个比多',7.34)])
        self.assertEqual(next(r for r in rows if r['source']=='bilibili-subtitle')['mentionRole'],'comparison')

    def test_missing_low_confidence_or_background_ocr_cannot_disprove_cc(self):
        screens=self.comparison_screen()
        for variant in ([],screens[:1],[{**r,'score':.5} for r in screens],
                        [{**r,'box':[[0,0],[5,0],[5,40],[0,40]]} for r in screens]):
            rows=classify([*variant,caption('看着齁比多',7.34)])
            self.assertEqual(next(r for r in rows if r['source']=='bilibili-subtitle')['mentionRole'],'comparison')

    def test_value_for_money_does_not_poison_later_dishes(self):
        records = [caption("因为我觉得性价比", 12.5), caption("炙烤鱿鱼", 30.5),
                   caption("龙虾意面", 31.5), caption("烤五指山黑猪肋排", 35)]
        rows = classify(records)
        self.assertTrue(all(row["mentionRole"] == "current" for row in rows))
        candidates = extract_dish_evidence(records)["candidates"]
        self.assertEqual({c["name"] for c in candidates}, {"炙烤鱿鱼", "龙虾意面", "烤五指山黑猪肋排"})
        self.assertTrue(all(not c.get("contextUncertain") and not c.get("autoSelectable") for c in candidates))

    def test_real_comparison_after_value_for_money_still_applies(self):
        rows = classify([caption("性价比高，但是像武汉热干面", 1), caption("热干面", 2)])
        self.assertEqual(rows[0]["mentionRole"], "comparison")
        self.assertEqual(rows[1]["mentionRole"], "comparison")
        self.assertTrue(any(row.get("mentionRole") == "comparison" for row in classify([caption("这道菜性价比比别家高")])) )

    def test_only_false_comparison_cache_is_invalidated(self):
        stale = {"candidateAudit": {"decisions": [{"text": "因为我觉得性价比", "reason": "comparison-reference"}]}}
        self.assertTrue(requires_context_refresh(stale))
        self.assertTrue(requires_context_refresh({"dishCandidates": [{"contextEvidence": [{"text": "因为我觉得性价比"}]}]}))
        self.assertFalse(requires_context_refresh({"candidateAudit": {"decisions": [{"text": "这道菜性价比比别家高", "reason": "comparison-reference"}]}}))
        self.assertFalse(requires_context_refresh({"candidateAudit": {"decisions": [{"text": "因为我觉得性价比", "reason": "not-dish"}]}}))

    def test_server_forces_reextraction_for_stale_work_cache(self):
        import server
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / 'analysis-work/BV123'
            work.mkdir(parents=True)
            (work / 'result.json').write_text(json.dumps({'candidateAudit': {'decisions': [
                {'text': '因为我觉得性价比', 'reason': 'comparison-reference'}]}}), encoding='utf-8')
            with patch.object(server, 'analyze_video_media', return_value={'dishCandidates': []}) as analyze:
                result = server.run_analysis_video({'id': 'BV123'}, root, None, None)
            self.assertTrue(analyze.call_args.args[0]['forceAnalysis'])
            self.assertEqual(result['contextRulesVersion'], CONTEXT_RULES_VERSION)

    def test_server_reuses_unaffected_cache(self):
        import server
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(server, 'analyze_video_media', return_value={'dishCandidates': []}) as analyze:
                server.run_analysis_video({'id': 'BV123'}, Path(directory), None, None)
            self.assertFalse(analyze.call_args.args[0].get('forceAnalysis', False))

    def test_comparison_then_short_caption(self):
        records = [caption("麻酱拌面9", 35), caption("如果想起什么热干面", 40), caption("热干面", 42), caption("武汉大排热干面两份面的量", 66)]
        result = extract_dish_evidence(records)
        self.assertEqual([c["name"] for c in result["candidates"]], ["麻酱拌面"])
        self.assertEqual(result["candidates"][0]["price"], 9)

    def test_later_independent_introduction(self):
        rows = [caption("想起热干面", 1), caption("这是武汉热干面18元", 12)]
        self.assertIn("武汉热干面", [c["name"] for c in extract_dish_evidence(rows)["candidates"]])

    def test_current_subject_survives(self):
        result = extract_dish_evidence([caption("麻酱拌面比热干面更香")])
        self.assertEqual([c["name"] for c in result["candidates"]], ["麻酱拌面"])

    def test_uncertain_price_not_published_or_selected(self):
        result = extract_dish_evidence([caption("想起别家的面", 1), caption("牛肉面25", 3)])
        item = result["candidates"][0]
        self.assertTrue(item["contextUncertain"])
        self.assertIsNone(item["price"])
        self.assertFalse(item["autoSelectable"])

    def test_menu_and_subtitle_same_frame(self):
        menu = dict(text="葱烤大排面22元", source="ocr", time=1, image="x.jpg", box=[[148,21],[213,19],[224,360],[160,362]], frameHeight=1440)
        subtitle = dict(menu, text="辣肉拌面", box=[[296,925],[500,925],[500,980],[296,980]])
        result = extract_dish_evidence([menu, subtitle])
        self.assertEqual([c["name"] for c in result["candidates"]], ["辣肉拌面"])
        self.assertTrue(any("menu" in r["reason"] for r in result["filteredMentions"]))

    def test_vertical_columns_not_joined(self):
        a = dict(text="大排面22", source="ocr", image="x", time=1, box=[[0,0],[40,0],[40,240],[0,240]])
        b = dict(a, text="牛肉面24", box=[[45,0],[85,0],[85,240],[45,240]])
        self.assertEqual(len(combine_same_row_ocr([a,b])), 2)

    def test_price_column_marks_unpriced_menu_without_hiding_large_subtitle(self):
        def box(text, x, y, h=36):
            return dict(text=text, source='ocr', image='menu.jpg', time=5.5, frameHeight=1440,
                        box=[[x,y],[x+150,y],[x+150,y+h],[x,y+h]])
        records = [box(t,140,470+i*42) for i,t in enumerate(['白灼虾','蒸扇贝','清蒸鱼'])]
        records += [box(t,405,470+i*42) for i,t in enumerate(['88元/份','58元/份','68元/份'])]
        records += [box('尖椒炒肉',180,800), box('番茄炒鸡蛋',183,842), box('萝卜干煎鸡蛋28',180,900,85)]
        result = classify(records)
        self.assertTrue(all(r['evidenceRole']=='menu' for r in result[:-1]))
        self.assertEqual(result[-1]['evidenceRole'],'caption')

    def test_sparse_labels_are_not_a_menu_column(self):
        rows = [dict(text='陈皮牛肉',source='ocr',image='a',time=1,
                     box=[[140,800],[300,800],[300,860],[140,860]],frameHeight=1440)]
        self.assertEqual(classify(rows)[0]['evidenceRole'],'caption')

    def test_tilted_menu_prices_and_unpriced_right_column(self):
        def row(text,x,y,h=36,angle=20):
            a=math.radians(angle)
            def p(dx,dy):return [dx*math.cos(a)-dy*math.sin(a),dx*math.sin(a)+dy*math.cos(a)]
            return dict(text=text,source='ocr',image='tilted',time=21.5,frameHeight=1440,
                        box=[p(x,y),p(x+140,y),p(x+140,y+h),p(x,y+h)])
        rows=[row(text,400,470+i*44) for i,text in enumerate(['88元/份','58元/份','68元/份'])]
        rows += [row('蒸扇贝',140,470),row('白灼虾',650,514),row('黄豆焖鱼',645,558),
                 row('萝卜干煎鸡蛋28',200,900,85,0)]
        classified=classify(rows)
        self.assertTrue(all(r['evidenceRole']=='menu' for r in classified[:-1]))
        self.assertEqual(classified[-1]['evidenceRole'],'caption')

    def test_no_price_labels_still_retained(self):
        for name in ("陈皮牛肉", "白鹭鸭炖翅", "秃黄油捞饭"):
            self.assertEqual(extract_dish_evidence([caption(name)])["candidates"][0]["name"], name)


if __name__ == "__main__":
    unittest.main()
