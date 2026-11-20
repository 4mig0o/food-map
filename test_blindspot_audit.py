import copy
import json
import tempfile
import unittest
from pathlib import Path

from audit_blindspots import (apply_findings, build, count_names, dense,
                              intervals, name_check, uncovered, visual_navigation,local)


def fixture():
    return {'media':{'duration':60}, 'frameTimes':{'one.jpg':0,'two.jpg':5,'three.jpg':30,'four.jpg':59.5},
            'ocr':{'items':[{'time':10,'image':'two.jpg','subtitleLines':[{'text':'四喜烤麸28'}]},
                            {'time':30,'image':'three.jpg','subtitleLines':[{'text':'这是豆腐'}]}]},
            'dishCandidates':[{'name':'四喜烤麸','sourceTime':10,'variant':'小份'},
                              {'name':'四喜烤麸','sourceTime':10,'variant':'大份'},
                              {'name':'豆腐','sourceTime':30}],
            'analysisComplete':True,'frameCoverage':{'complete':True}}


class BlindspotAuditTests(unittest.TestCase):
    def test_original_currency_quote_is_preserved_without_cny_publish_evidence(self):
        from restore_blindspot_drafts import candidate
        data = fixture()
        appearance = {'name':'四喜烤麸','raw':'四喜烤麸28','sourceTime':10,
            'price':None,'priceStatus':'unknown','priceEvidence':'四喜烤麸28','priceTime':10,
            'priceObservations':[{'price':28,'currency':'HKD','evidence':'四喜烤麸28','time':10}],
            'images':[],'reason':'Original HKD quote, no CNY conversion.'}
        row = candidate(data, appearance, Path.cwd(), 'BV1234567890')
        self.assertIsNone(row['price'])
        self.assertEqual(row['priceEvidence'], '')
        self.assertIsNone(row['priceTime'])
        self.assertEqual(row['priceObservations'][0]['currency'], 'HKD')
        self.assertEqual(row['priceObservations'][0]['evidence'], '四喜烤麸28')
        self.assertEqual(row['priceObservations'][0]['time'], 10)
        bad = copy.deepcopy(appearance)
        bad['priceObservations'][0]['evidence'] = 'invented quote'
        with self.assertRaises(ValueError):
            candidate(data, bad, Path.cwd(), 'BV1234567890')

    def test_exact_base_names_count_once_but_keep_sizes(self):
        d=fixture();c=count_names(d,[])
        self.assertEqual(c['draftComplete'],2)
        self.assertEqual(c['specificationRecords'],3)
        self.assertEqual(len(c['records']),3)

    def test_named_dish_requires_original_time_not_own_declaration(self):
        d=fixture();d['dishCandidates']=[{'name':'佛跳墙','sourceTime':12,'nameEvidence':'佛跳墙'}]
        self.assertEqual(count_names(d,[])['unionComplete'],0)
        for time in [float('nan'),float('inf'),True,-1,80]:
            d['dishCandidates']=[{'name':'四喜烤麸','sourceTime':time}]
            self.assertEqual(count_names(d,[])['unionComplete'],0)

    def test_menu_comparison_narration_not_complete_name(self):
        d=fixture();d['dishCandidates'][0]['contextUncertain']=True
        d['dishCandidates'][1]['evidenceRole']='menu'
        d['dishCandidates'].append({'name':'主要味道','sourceTime':30})
        self.assertEqual(count_names(d,[])['draftComplete'],1)

    def test_similar_spellings_not_merged(self):
        d=fixture();d['ocr']['items'][0]['subtitleLines'] += [{'text':'四喜考麸28'}]
        d['dishCandidates'].append({'name':'四喜考麸','sourceTime':10})
        self.assertEqual(count_names(d,[])['draftComplete'],3)

    def test_hidden_text_still_produces_independent_visual_navigation(self):
        frames=[{'time':i/2,'image':f'{i}.jpg'} for i in range(120)]
        profiles={r['image']:{'phash':'ffffffffffffffff' if r['time']>=25 else '0000000000000000'} for r in frames}
        a=visual_navigation(frames,60,profiles)
        d=fixture();d['ocr']={};d['dishCandidates']=[]
        b=visual_navigation(frames,60,profiles)
        self.assertEqual(a,b)
        self.assertLessEqual(b['maxOverviewGap'],5)
        self.assertEqual(b['sceneChanges'][0]['time'],25)
        # This discovers a review interval, not automatically a named dish.
        self.assertNotIn('dish',b)

    def test_delete_known_name_detected_without_visual_inference(self):
        d=fixture();before=count_names(d,[])['names'];d['dishCandidates']=d['dishCandidates'][:2]
        self.assertIn('豆腐',set(before)-set(count_names(d,[])['names']))

    def test_intervals_overlap_no_holes_and_never_exceed_30(self):
        chunks=intervals(317.47)
        self.assertEqual(uncovered(317.47,chunks),[])
        self.assertTrue(all(b-a<=30.001 for a,b in chunks))
        self.assertTrue(all(a[1]-b[0]>=1.99 for a,b in zip(chunks,chunks[1:])))

    def test_generated_material_cannot_mark_reviewed(self):
        ledger={'duration':60}
        apply_findings(ledger,{})
        self.assertEqual(ledger['unviewedIntervals'],[[0,60]])
        self.assertEqual(ledger['reviewStatus'],'needs-review')
        with self.assertRaises(ValueError):
            apply_findings(ledger,{'viewedIntervals':[{'start':0,'end':60,'reviewer':'x','mode':'clip','evidence':['x']}]})

    def test_context_visual_is_not_an_unnamed_food(self):
        ledger={'duration':60,'conclusion':'stale accepted conclusion'}
        apply_findings(ledger,{'appearances':[{'start':12,'end':25,'images':['ad.jpg'],
            'reason':'advertisement, no current-store dish','verdict':'normal-exclusion','role':'context'}]})
        self.assertEqual(ledger['appearances'][0]['label'],'辅助画面/归属待查')
        self.assertEqual(ledger['imageOnlyClues'],0)
        self.assertNotIn('conclusion',ledger)

    def test_unconfirmed_clue_cannot_inflate_complete_name_count(self):
        d=fixture()
        for r in d['dishCandidates']:r['reviewTier']='clue'
        counts=count_names(d,[])
        self.assertEqual(counts['unionComplete'],0)
        self.assertEqual(len(counts['unconfirmedCompleteLookingLabels']),3)

    def test_review_appearance_cannot_invent_name_or_escape_root(self):
        with self.assertRaises(ValueError):
            apply_findings({'duration':60},{'appearances':[{'start':1,'end':5,'name':'佛跳墙','raw':'鱼香肉丝',
                'images':['raw.jpg'],'reason':'bad'}]})
        with self.assertRaises(ValueError):local(Path.cwd(),'../escape.jpg')

    def test_recovery_retains_time_precision_and_independent_price_unit(self):
        from PIL import Image
        from restore_blindspot_drafts import candidate
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg';(root/im).parent.mkdir(parents=True)
            Image.new('RGB',(12,12),'red').save(root/im)
            d={'frameTimes':{im:98.28},'ocr':{'items':[
                {'time':97.76,'image':im,'subtitleLines':[{'text':'我点的是大肉蟹啊3只'}]},
                {'time':100.36,'image':im,'subtitleLines':[{'text':'198一斤'}]}]}}
            a={'name':'大肉蟹','sourceTime':97.76,'raw':'我点的是大肉蟹啊3只','images':[im],
                'recommendedImage':im,'price':198,'priceUnit':'元/斤','priceEvidence':'198一斤','priceTime':100.36,
                'quantity':3,'quantityUnit':'只','reason':'actual source frame'}
            r=candidate(d,a,root,vid)
            self.assertEqual((r['sourceTime'],r['priceTime'],r['imageTime']),(97.76,100.36,98.28))
            self.assertEqual(r['price'],198)
            self.assertEqual(r['priceUnit'],'元/斤')
            self.assertFalse(r['selected']);self.assertFalse(r['autoSelectable'])
            a['priceEvidence']='198元一只'
            with self.assertRaises(ValueError):candidate(d,a,root,vid)

    def test_reviewed_price_conflict_preserves_timed_quotes_without_choosing_lowest(self):
        from restore_blindspot_drafts import candidate
        d={'ocr':{'items':[
            {'time':10,'subtitleLines':[{'text':'海肠捞饭428'}]},
            {'time':31.5,'subtitleLines':[{'text':'小份的是299'}]},
            {'time':136.5,'subtitleLines':[{'text':'299.6'}]}]}}
        a={'name':'海肠捞饭','raw':'海肠捞饭428','sourceTime':10,'images':[],
           'reason':'small portion quotes differ','priceStatus':'conflict','price':None,
           'priceObservations':[{'price':428,'evidence':'海肠捞饭428','time':10},
                                {'price':299,'evidence':'小份的是299','time':31.5},
                                {'price':299.6,'evidence':'299.6','time':136.5}]}
        row=candidate(d,a,Path.cwd(),'BV1234567890')
        self.assertIsNone(row['price']);self.assertIsNone(row['priceTime'])
        self.assertEqual(row['priceStatus'],'conflict');self.assertTrue(row['priceConflict'])
        self.assertFalse(row['evidenceCheck']['priceConsistent']);self.assertFalse(row['selected'])
        self.assertEqual([q['price'] for q in row['priceObservations']],[428,299,299.6])
        for bad in [dict(a,price=299),dict(a,priceObservations=a['priceObservations'][:1]),
                    dict(a,priceObservations=[dict(q,evidence='made up') for q in a['priceObservations']])]:
            with self.assertRaises(ValueError):candidate(d,bad,Path.cwd(),'BV1234567890')

    def test_unnamed_visual_blocks_completion_and_tasting_can_span_long_time(self):
        ledger={'duration':60}
        notes={'viewedIntervals':[{'start':a,'end':b,'mode':'overview','reviewer':'agent','evidence':['sheet.jpg']} for a,b in intervals(60)],
               'appearances':[{'start':2,'end':58,'images':['raw.jpg'],'reason':'same dish shown repeatedly','verdict':'unnamed-visual','role':'tasting'}],
               'finalConclusion':'complete','resolvedAllOverviewAmbiguities':True}
        apply_findings(ledger,notes)
        self.assertEqual(ledger['longUnlinkedIntervals'],[])
        self.assertEqual(ledger['appearances'][0]['label'],'未命名菜品画面')
        self.assertEqual(ledger['imageOnlyClues'],1)
        self.assertNotEqual(ledger['reviewStatus'],'reviewed-within-recorded-scope')
        self.assertFalse(ledger['appearances'][0]['selected'])

    def test_order_name_and_later_ocr_price_keep_separate_provenance(self):
        from PIL import Image
        from restore_blindspot_drafts import candidate
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg'
            (root/im).parent.mkdir(parents=True);Image.new('RGB',(12,12),'red').save(root/im)
            d={'frameTimes':{im:80},
               'subtitle':{'items':[{'from':17.5,'to':19,'content':'来一个那个烩酥肉'}]},
               'ocr':{'items':[{'time':70,'image':im,'subtitleLines':[{'text':'这个35（小酥肉）'}]}]}}
            # Match the project's timed subtitle structure through raw_records.
            from audit_dish_recall import raw_records
            from unittest.mock import patch
            records=[{'source':'bilibili-subtitle','time':17.5,'text':'来一个那个烩酥肉'},
                     {'source':'ocr','time':70,'text':'这个35（小酥肉）','image':im}]
            a={'name':'烩酥肉','raw':'来一个那个烩酥肉','sourceTime':17.5,'sourcePhase':'order',
               'price':35,'priceEvidence':'这个35（小酥肉）','priceTime':70,'images':[im],
               'recommendedImage':im,'reason':'reviewed current order and later serving'}
            with patch('restore_blindspot_drafts.raw_records',return_value=records):
                row=candidate(d,a,root,vid)
                self.assertEqual(row['observations'][0]['phase'],'order')
                self.assertEqual(row['priceSource'],'ocr')
                self.assertEqual((row['sourceTime'],row['priceTime'],row['imageTime']),(17.5,70,80))
                self.assertFalse(row['selected'])
                a['sourcePhase']='menu'
                with self.assertRaises(ValueError):candidate(d,a,root,vid)

    def test_field_correction_replaces_exact_name_without_duplicate_and_rejects_stale_source(self):
        from unittest.mock import patch
        from PIL import Image
        from audit_blindspots import write,read,digest
        from restore_blindspot_drafts import prepare
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg'
            (root/im).parent.mkdir(parents=True);Image.new('RGB',(12,12),'red').save(root/im)
            source=root/'analysis-results'/f'{vid}.json'
            data={'dishCandidates':[{'name':'四喜烤麸','sourceTime':10,'price':None},
                                    {'name':'配菜','sourceTime':10,'price':28}],
                  'frameTimes':{im:10},'ocr':{'items':[{'time':10,'image':im,'subtitleLines':[{'text':'四喜烤麸28'}]}]}}
            write(source,data);write(root/'data/dish-review-progress.json',{})
            finding={'name':'四喜烤麸','sourceTime':10,'raw':'四喜烤麸28','images':[im],'recommendedImage':im,
                     'price':28,'priceEvidence':'四喜烤麸28','priceTime':10,'reason':'independent reviewed quote',
                     'verdict':'field-issue','replaces':'四喜烤麸',
                     'supersedes':['配菜'],'supersedesReason':'same combined dish, not a separate order'}
            audit=root/'audit';write(audit/'stores'/f'{vid}.json',{'sourceHash':digest(source),'appearances':[finding],'reviewStatus':'needs-review'})
            with patch('restore_blindspot_drafts.analysis_fingerprint',return_value='fixture'):
                result=prepare(root,audit,root/'evaluation',[vid])
                after=read(root/'evaluation'/f'{vid}.json')['dishCandidates']
                self.assertEqual(len(after),1);self.assertEqual(after[0]['price'],28)
                self.assertFalse(after[0]['selected']);self.assertEqual(read(source),data)
                self.assertEqual(result['rows'][0]['changes'][0]['changeType'],'field-correction')
                self.assertEqual(after[0]['auditRecovery']['supersededRecords'][0]['name'],'配菜')
                self.assertEqual(result['rows'][0]['changes'][0]['supersededNames'],['配菜'])
                # A merely similar spelling must not silently identify a row to merge.
                finding['supersedes']=['配蔡']
                write(audit/'stores'/f'{vid}.json',{'sourceHash':digest(source),'appearances':[finding],'reviewStatus':'needs-review'})
                with self.assertRaises(ValueError):prepare(root,audit,root/'wrong-merge',[vid])
                finding['supersedes']=['配菜']
                write(source,dict(data,analysisRevision='someone-else-edited'))
                with self.assertRaises(ValueError):prepare(root,audit,root/'another-evaluation',[vid])

    def test_rename_collision_requires_explicit_ids_and_archives_both_rows(self):
        from unittest.mock import patch
        from PIL import Image
        from audit_blindspots import write,read,digest
        from restore_blindspot_drafts import prepare
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg'
            (root/im).parent.mkdir(parents=True);Image.new('RGB',(12,12),'red').save(root/im)
            data={'dishCandidates':[{'candidateId':'a','name':'自切爬山鸡'}, {'candidateId':'b','name':'白切爬山鸡'}],
                  'frameTimes':{im:10},'ocr':{'items':[{'time':10,'image':im,'subtitleLines':[{'text':'白切爬山鸡75'}]}]}}
            source=root/'analysis-results'/f'{vid}.json';write(source,data);write(root/'data/dish-review-progress.json',{})
            f={'name':'白切爬山鸡','raw':'白切爬山鸡75','sourceTime':10,'images':[im],'recommendedImage':im,
               'price':75,'priceEvidence':'白切爬山鸡75','priceTime':10,'reason':'same original label and same dish',
               'verdict':'name-correction','replaces':'自切爬山鸡'}
            audit=root/'audit';ledger={'sourceHash':digest(source),'appearances':[f],'reviewStatus':'needs-review'}
            write(audit/'stores'/f'{vid}.json',ledger)
            with patch('restore_blindspot_drafts.analysis_fingerprint',return_value='fixture'):
                with self.assertRaises(ValueError):prepare(root,audit,root/'collision',[vid])
                f.update(replaceCandidateIds=['a','b'],replaceCandidatesReason='two reviewed rows for same dish')
                write(audit/'stores'/f'{vid}.json',ledger)
                prepare(root,audit,root/'explicit',[vid]);rows=read(root/'explicit'/f'{vid}.json')['dishCandidates']
                self.assertEqual(len(rows),1);self.assertEqual(rows[0]['name'],'白切爬山鸡')
                self.assertEqual(len(rows[0]['auditRecovery']['previousRecords']),2)
                self.assertEqual(read(source),data)
                # Separating a parenthesized specification renames the same
                # exact row; it must not be mistaken for a second target.
                data['dishCandidates']=[{'candidateId':'s','name':'白切爬山鸡（半只）'}]
                write(source,data)
                f.pop('replaceCandidateIds');f.pop('replaceCandidatesReason')
                f.update(replaces='白切爬山鸡（半只）',variant='半只')
                ledger['sourceHash']=digest(source);write(audit/'stores'/f'{vid}.json',ledger)
                prepare(root,audit,root/'specification',[vid])
                rows=read(root/'specification'/f'{vid}.json')['dishCandidates']
                self.assertEqual(len(rows),1);self.assertEqual(rows[0]['variant'],'半只')
                # Legacy rows may themselves share an ID. Exact record digests
                # identify each row without treating a duplicated ID as unique.
                import hashlib
                data['dishCandidates']=[{'candidateId':'same','name':'白切爬山鸡','price':75},
                                        {'candidateId':'same','name':'白切爬山鸡','price':None}]
                write(source,data)
                f.update(replaces='白切爬山鸡',variant='',replaceCandidatesReason='same original serving with duplicated legacy IDs',
                    replaceRecordHashes=[hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False).encode()).hexdigest() for x in data['dishCandidates']])
                ledger['sourceHash']=digest(source);write(audit/'stores'/f'{vid}.json',ledger)
                prepare(root,audit,root/'legacy-hashes',[vid])
                rows=read(root/'legacy-hashes'/f'{vid}.json')['dishCandidates']
                self.assertEqual(len(rows),1);self.assertEqual(len(rows[0]['auditRecovery']['previousRecords']),2)

    def test_reviewed_total_excluded_from_drafts_but_original_row_archived(self):
        from unittest.mock import patch
        from PIL import Image
        from audit_blindspots import write,read,digest
        from restore_blindspot_drafts import prepare
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg'
            (root/im).parent.mkdir(parents=True);Image.new('RGB',(12,12),'red').save(root/im)
            original={'name':'蒸饺炖汤','sourceTime':22.75,'price':57}
            data={'dishCandidates':[original],'frameTimes':{im:24},'analysisVersion':'old-version'}
            source=root/'analysis-results'/f'{vid}.json';write(source,data)
            write(root/'data/dish-review-progress.json',{})
            finding={'retireCandidateName':'蒸饺炖汤','images':[im],'start':20,'end':26,
                     'role':'context','verdict':'normal-exclusion','reason':'whole meal quote, not a dish'}
            audit=root/'audit';write(audit/'stores'/f'{vid}.json',{'sourceHash':digest(source),'appearances':[finding],'reviewStatus':'needs-review'})
            with patch('restore_blindspot_drafts.analysis_fingerprint',return_value='fixture'):
                report=prepare(root,audit,root/'evaluation',[vid]);out=read(root/'evaluation'/f'{vid}.json')
                self.assertEqual(out['dishCandidates'],[]);self.assertEqual(out['analysisVersion'],'old-version')
                self.assertEqual(out['auditExcludedCandidates'][0]['previousRecord'],original)
                self.assertIn('audit-reviewed-exclusion',out['filteredMentions'][0]['reason'])
                self.assertEqual(report['rows'][0]['changes'][0]['changeType'],'exclusion')
                self.assertEqual(read(source),data)
                finding['retireCandidateName']='蒸饺吨汤'
                write(audit/'stores'/f'{vid}.json',{'sourceHash':digest(source),'appearances':[finding],'reviewStatus':'needs-review'})
                with self.assertRaises(ValueError):prepare(root,audit,root/'bad',[vid])

    def test_material_closeout_keeps_evidence_limit_distinct_from_no_omission(self):
        from audit_blindspots import uncovered
        self.assertEqual(uncovered(165.92000000000002,[[0,165.92]]),[])
        self.assertEqual(uncovered(165.92,[[0,165.91]]),[[165.91,165.92]])
        from copy import deepcopy
        ledger={'duration':20}
        notes={'viewedIntervals':[{'start':0,'end':20,'mode':'dense-frames','evidence':['actual-sheet.jpg'],'reviewer':'actual reviewer'}],
               'appearances':[{'start':4,'end':8,'images':['frame.jpg'],'reason':'caption does not name the shown dish',
                 'verdict':'needs-context','role':'presentation','reviewDisposition':'evidence-insufficient-after-local-review',
                 'checkedSources':['full-timeline-frames','original-ocr']}],
               'reviewPassCloseout':{'status':'closed-with-evidence-limits','closedAt':'2026-10-28','reason':'actual local materials reviewed','remainingEvidenceIssues':1}}
        apply_findings(ledger,notes)
        self.assertTrue(ledger['reviewPassClosed'])
        self.assertNotEqual(ledger['reviewStatus'],'reviewed-within-recorded-scope')
        self.assertNotIn('conclusion',ledger)
        for mutation in ['unviewed','unchecked','wrong-count','false-pass']:
            bad=deepcopy(notes)
            if mutation=='unviewed':bad['viewedIntervals'][0]['end']=10
            if mutation=='unchecked':bad['appearances'][0].pop('checkedSources')
            if mutation=='wrong-count':bad['reviewPassCloseout']['remainingEvidenceIssues']=0
            if mutation=='false-pass':bad['reviewPassCloseout']['status']='closed-within-scope'
            with self.assertRaises(ValueError):apply_findings({'duration':20},bad)

    def test_explicit_image_reading_recovers_missing_ocr_character_without_rewriting_ocr(self):
        from PIL import Image
        from copy import deepcopy
        from restore_blindspot_drafts import candidate
        from audit_blindspots import digest
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vid='BV1234567890';im=f'analysis-work/{vid}/frame.jpg'
            (root/im).parent.mkdir(parents=True);Image.new('RGB',(12,12),'red').save(root/im)
            data={'frameTimes':{im:18.5},'ocr':{'items':[{'time':18.5,'image':im,'subtitleLines':[{'text':'口香扶风臊子面'}]}]}}
            original=deepcopy(data)
            reading={'text':'一口香扶风臊子面','time':18.5,'image':im,'imageHash':digest(root/im),
                     'reviewer':'primary actual image reader','readAt':'2026-10-28'}
            a={'name':'一口香扶风臊子面','raw':reading['text'],'sourceTime':18.5,'images':[im],
               'recommendedImage':im,'reason':'original caption visually read','auditedTranscription':reading}
            row=candidate(data,a,root,vid)
            self.assertEqual(row['evidenceSource'],'audit-frame-transcription')
            self.assertFalse(row['selected']);self.assertEqual(data,original)
            context=deepcopy(a);context['contextOnlyImage']=True;context['recommendedImage']=''
            text_only=candidate(data,context,root,vid)
            self.assertEqual(text_only['image'],'');self.assertEqual(text_only['imageCandidates'],[])
            self.assertEqual(text_only['imageSelection']['status'],'needs-presentation')
            bad=deepcopy(a);bad['auditedTranscription']['imageHash']='changed'
            with self.assertRaises(ValueError):candidate(data,bad,root,vid)
            bad=deepcopy(a);bad['auditedTranscription']['time']=19
            with self.assertRaises(ValueError):candidate(data,bad,root,vid)
            bad=deepcopy(a);bad['auditedTranscription']['reviewer']=''
            with self.assertRaises(ValueError):candidate(data,bad,root,vid)

    def test_build_protects_archived_keeps_original_priority_and_paused_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'data').mkdir();(root/'analysis-results').mkdir();(root/'work/recall-audit-after-20261027').mkdir(parents=True)
            names=['BV1234567890','BV1234567891','BV1234567892']
            def save(path,data):path.write_text(json.dumps(data),encoding='utf-8')
            save(root/'data/restaurants.json',[{'name':v,'sourceVideoId':v,'dishes':[]} for v in names])
            save(root/'data/dish-review-progress.json',{names[1]:{'state':'completed'}})
            save(root/'data/confirmed-restaurants.json',[])
            save(root/'work/recall-audit-after-20261027/summary.json',{'rows':[{'id':names[0],'ordinary':0}]})
            d=fixture();d['dishCandidates'] += [{'name':'四喜考麸','sourceTime':10}];d['ocr']['items'][0]['subtitleLines'] += [{'text':'四喜考麸28'}]
            save(root/'analysis-results'/f'{names[0]}.json',d)
            s=build(root,root/'work/test')
            self.assertEqual(s['total'],1)
            self.assertEqual(s['rows'][0]['unionComplete'],3)
            self.assertTrue(s['rows'][0]['priority'])
            self.assertEqual(s['archivedProtected'],[names[1]])
            self.assertEqual(s['pausedUnscanned'],[names[2]])
            self.assertTrue(s['protectedUnchanged'])
            self.assertEqual(json.loads((root/'work/test/stores'/f'{names[0]}.json').read_text('utf-8'))['reviewStatus'],'needs-review')


if __name__=='__main__':unittest.main()
