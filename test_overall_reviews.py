"""All writes and HTTP serving in this suite use temporary roots."""
import copy
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import overall_reviews as reviews
import server
import rebuild_verified_data as rebuild

BV = "BV1DEEX61EJm"
OTHER = "BV1rD3i6PEgy"


class OverallReviewsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'data').mkdir()
        self.store = dict(id='video-' + BV, sourceVideoId=BV, name='Store', province='P', city='C', address='A', dishes=[], review='Legacy paraphrase')
        self.write('data/restaurants.json', [self.store])
        media = self.root / 'analysis-work' / BV
        media.mkdir(parents=True)
        (media / 'audio.wav').write_bytes(b'0123456789')
        (media / 'video.m4s').write_bytes(b'abcdefghij')

    def write(self, path, data):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding='utf-8')

    def body(self, status='verified', version=0):
        return dict(expectedVersion=version, status=status,
                    segments=[dict(startTime=1, endTime=4, sentences=[dict(text='Actual words', startTime=1, endTime=3, reviewed=True, evidence=dict(sourceVideoId=BV))])],
                    checkedRanges=[dict(sourceVideoId=BV, startTime=0, endTime=5)],
                    verification=dict(method='original-media', confirmed=True))

    def assert_bad(self, body):
        with self.assertRaises(reviews.ReviewError) as error:
            reviews.save_review(self.root, BV, body)
        self.assertEqual(error.exception.status, 400)
        self.assertTrue(error.exception.fields)

    def test_get_is_read_only_and_never_promotes_candidates(self):
        source = dict(schemaVersion=1, records={BV: dict(version=1, status='pending', segments=self.body()['segments'], candidates=['raw'])})
        self.write('data/store-overall-reviews.json', source)
        before = reviews.source_path(self.root).read_bytes()
        result = reviews.get_review(self.root, BV)
        self.assertEqual(result['version'], 1)
        self.assertEqual(result['materials']['audio'], f'/api/restaurants/{BV}/overall-review/media/audio')
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertEqual(row['review'], '')
        self.assertEqual(row['overallReview']['segments'], [])
        self.assertNotIn('candidates', row['overallReview'])
        self.assertEqual(row['overallReviewStatus'], 'pending')
        self.assertEqual(before, reviews.source_path(self.root).read_bytes())

    def test_missing_source_and_store(self):
        self.assertEqual(reviews.get_review(self.root, BV)['version'], 0)
        self.assertFalse(reviews.source_path(self.root).exists())
        with self.assertRaises(reviews.ReviewError):
            reviews.get_review(self.root, OTHER)
        (self.root / 'analysis-work' / BV / 'audio.wav').unlink()
        (self.root / 'analysis-work' / BV / 'video.m4s').unlink()
        self.assertEqual(reviews.get_review(self.root, BV)['record']['status'], 'missing-media')
        self.assert_bad(self.body())

    def test_publish_withdraw_backups_and_immutable_metadata(self):
        seed = dict(schemaVersion=1, records={BV: dict(version=0, status='pending', candidates=['keep'], legacyReview='archive', preparation={'duration': 20})}, legacyReviews={BV: 'root archive'})
        self.write('data/store-overall-reviews.json', seed)
        before = (self.root / 'data/restaurants.json').read_bytes()
        body = self.body()
        body['candidates'] = ['overwrite']
        self.assertEqual(reviews.save_review(self.root, BV, body)['version'], 1)
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertEqual(row['review'], 'Actual words')
        self.assertEqual(row['legacyReview'], 'Legacy paraphrase')
        reviews.save_review(self.root, BV, self.body('pending', 1))
        source = reviews.load_source(self.root)
        self.assertEqual(source['records'][BV]['candidates'], ['keep'])
        self.assertEqual(source['records'][BV]['legacyReview'], 'archive')
        self.assertEqual(source['legacyReviews'], seed['legacyReviews'])
        self.assertEqual(reviews.decorate_restaurants(self.root, [self.store])[0]['review'], '')
        backups = list((self.root / 'data/overall-review-backups').glob('*.json'))
        self.assertEqual(len(backups), 2)
        self.assertEqual(json.loads(backups[0].read_text())['schemaVersion'], 1)
        self.assertEqual(before, (self.root / 'data/restaurants.json').read_bytes())
        self.assertEqual(list((self.root / 'data').glob('*.tmp')), [])

    def test_validation_guards(self):
        for mutate in (
            lambda b: b['verification'].update(method='automatic'),
            lambda b: b['verification'].update(confirmed=False),
            lambda b: b['verification'].update(confirmed='true'),
            lambda b: b.update(checkedRanges=[]),
            lambda b: b['segments'][0]['sentences'][0].update(reviewed=False),
            lambda b: b['segments'][0]['sentences'][0]['evidence'].update(sourceVideoId=OTHER),
            lambda b: b['checkedRanges'][0].update(sourceVideoId=OTHER),
            lambda b: b['segments'][0]['sentences'][0].update(endTime=7),
            lambda b: b['segments'][0].update(startTime=-1),
            lambda b: b['segments'][0].update(endTime=float('nan')),
            lambda b: b['checkedRanges'][0].update(endTime=2),
            lambda b: b.update(expectedVersion=True),
        ):
            body = self.body()
            mutate(body)
            self.assert_bad(body)

    def test_duration_limit_and_adjacent_coverage(self):
        self.write('data/store-overall-reviews.json', dict(schemaVersion=1, records={BV: dict(version=0, preparation={'duration': 4})}))
        self.assert_bad(self.body())
        body = self.body()
        body['checkedRanges'] = [dict(sourceVideoId=BV, startTime=0, endTime=2), dict(sourceVideoId=BV, startTime=2, endTime=4)]
        self.assertEqual(reviews.save_review(self.root, BV, body)['version'], 1)

    def test_no_summary_requires_manual_check(self):
        body = self.body('no-summary')
        body['segments'] = []
        invalid = copy.deepcopy(body)
        invalid['verification']['confirmed'] = False
        self.assert_bad(invalid)
        invalid = copy.deepcopy(body)
        invalid['checkedRanges'] = []
        self.assert_bad(invalid)
        reviews.save_review(self.root, BV, body)
        self.assertEqual(reviews.decorate_restaurants(self.root, [self.store])[0]['review'], '')

    def test_text_transcript_verification_publishes_without_listening(self):
        body = self.body()
        body['verification'] = dict(method='text-transcript', confirmed=True)
        self.assertEqual(reviews.save_review(self.root, BV, body)['version'], 1)
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertEqual(row['overallReviewStatus'], 'verified')
        self.assertEqual(row['overallReview']['verification']['method'], 'text-transcript')
        self.assertEqual(row['review'], 'Actual words')

    def test_text_transcript_needs_no_media_while_listening_does(self):
        (self.root / 'analysis-work' / BV / 'audio.wav').unlink()
        (self.root / 'analysis-work' / BV / 'video.m4s').unlink()
        self.assert_bad(self.body())
        body = self.body()
        body['verification'] = dict(method='text-transcript', confirmed=True)
        self.assertEqual(reviews.save_review(self.root, BV, body)['version'], 1)

    def test_subtitle_stream_dedupes_growing_lines(self):
        self.write(f'analysis-results/{BV}.json', dict(ocr=dict(items=[
            dict(time=1.0, subtitleLines=[dict(text='这家店')]),
            dict(time=1.6, subtitleLines=[dict(text='这家店总体')]),
            dict(time=2.2, subtitleLines=[dict(text='这家店总体还不错')]),
            dict(time=5.0, subtitleLines=[dict(text='bilibili')]),
            dict(time=6.0, subtitleLines=[dict(text='菜量偏小')]),
        ])))
        lines = reviews.subtitle_stream(self.root, BV)
        self.assertEqual([line['text'] for line in lines], ['这家店总体还不错', '菜量偏小'])
        self.assertEqual(lines[0]['endTime'], 2.2)
        self.assertEqual(reviews.get_review(self.root, BV)['subtitles'], lines)

    def test_draft_and_concurrent_conflict(self):
        def save(_):
            try:
                return reviews.save_review(self.root, BV, dict(expectedVersion=0, status='needs-verification', segments=[], checkedRanges=[], verification={}))['version']
            except reviews.ReviewError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(save, range(2))), [1, 409])

    def test_hand_edited_unverified_source_does_not_publish(self):
        bad = self.body()
        bad['verification'] = {}
        self.write('data/store-overall-reviews.json', dict(schemaVersion=1, records={BV: dict(bad, version=1)}))
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertEqual(row['overallReviewStatus'], 'needs-verification')
        self.assertEqual(row['review'], '')

    def test_rebuild_merges_after_manual_and_preserves_legacy(self):
        self.write('data/confirmed-restaurants.json', {BV: self.store})
        reviews.save_review(self.root, BV, self.body())
        with patch.multiple(rebuild, ROOT=self.root, RESULTS=self.root / 'analysis-results', ADDRESS_FILE=self.root / 'data/address-verifications.json', EXCLUDED_FILE=self.root / 'data/excluded-videos.json'):
            rows, _, _ = rebuild.build()
        self.assertEqual(rows[0]['overallReview']['status'], 'verified')
        self.assertEqual(rows[0]['review'], 'Legacy paraphrase')

    def test_reading_edition_requires_current_verified_words_and_times(self):
        saved = reviews.save_review(self.root, BV, self.body())['record']
        segment = saved['segments'][0]
        digest = reviews.reading_key(segment)
        self.write('data/store-overall-review-readings.json',
                   {'readings': {BV: {digest: {'text': '已断句的本段原话。'}}}})
        store = server.visitor_stores(self.root)[0]
        self.assertEqual(store['quotes'], ['已断句的本段原话。'])
        self.assertEqual(reviews.get_review(self.root, BV)['record']['segments'][0], segment)
        self.assertNotEqual(reviews.segment_reading({**segment, 'endTime': segment['endTime']+1},
                            {digest: {'text': store['quotes'][0]}}), store['quotes'][0])
        new = self.body(version=saved['version'])
        new['segments'][0]['sentences'][0]['text'] = '我觉得不错。'
        reviews.save_review(self.root, BV, new)
        self.assertIn('我觉得不错。', server.visitor_stores(self.root)[0]['quotes'][0])
        current = reviews.get_review(self.root, BV)['version']
        reviews.save_review(self.root, BV, {**self.body('no-summary', version=current), 'segments': []})
        self.assertEqual(server.visitor_stores(self.root)[0]['quotes'], [])

    def test_http_range_and_contract(self):
        class QuietHandler(server.FoodMapHandler):
            def log_message(self, *args):
                pass
        with patch.object(server, 'ROOT', self.root):
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                def request(path, headers=None, method='GET', body=None):
                    conn = HTTPConnection('127.0.0.1', httpd.server_port)
                    conn.request(method, path, body=body, headers=headers or {})
                    response = conn.getresponse()
                    result = response.status, dict(response.getheaders()), response.read()
                    conn.close()
                    return result
                route = f'/api/restaurants/{BV}/overall-review'
                self.assertEqual(json.loads(request(route)[2])['version'], 0)
                for kind, content, mime in [('audio', b'0123456789', 'audio/wav'), ('video', b'abcdefghij', 'video/mp4')]:
                    url = route + '/media/' + kind
                    code, headers, data = request(url)
                    self.assertEqual((code, data, headers['Content-Type']), (200, content, mime))
                    for range_value, expected, content_range in [('bytes=2-5', content[2:6], 'bytes 2-5/10'), ('bytes=7-', content[7:], 'bytes 7-9/10'), ('bytes=-3', content[-3:], 'bytes 7-9/10'), ('bytes=8-999', content[8:], 'bytes 8-9/10')]:
                        code, headers, data = request(url, {'Range': range_value})
                        self.assertEqual((code, data, headers['Content-Range']), (206, expected, content_range))
                    for value in ['bytes=99-', 'bytes=5-2', 'bytes=0-1,3-4', 'bytes=-0', 'bytes=-', 'nonsense']:
                        code, headers, data = request(url, {'Range': value})
                        self.assertEqual((code, headers['Content-Range'], data), (416, 'bytes */10', b''))
                invalid = self.body()
                invalid['segments'][0]['sentences'][0]['evidence']['sourceVideoId'] = OTHER
                code, _, content = request(route, {'Content-Type': 'application/json'}, 'POST', json.dumps(invalid))
                self.assertEqual(code, 400)
                self.assertIn('segments[0].sentences[0].evidence.sourceVideoId', json.loads(content)['fields'])
                payload = json.dumps(self.body('pending'))
                self.assertEqual(request(route, {'Content-Type': 'application/json'}, 'POST', payload)[0], 200)
                self.assertEqual(request(route, {'Content-Type': 'application/json'}, 'POST', payload)[0], 409)
                # 文字审核通道：不填原媒体确认，只按字幕核对，也必须能发布并保留方法标记。
                version = json.loads(request(route)[2])['version']
                text_body = self.body()
                text_body.update(expectedVersion=version, verification=dict(method='text-transcript', confirmed=True))
                code, _, content = request(route, {'Content-Type': 'application/json'}, 'POST', json.dumps(text_body))
                self.assertEqual(code, 200, content)
                published = json.loads(request(route)[2])
                self.assertEqual(published['record']['status'], 'verified')
                self.assertEqual(published['record']['verification']['method'], 'text-transcript')
                self.assertEqual(published['subtitles'], [])
                # 文字核对发布后，地图侧也应当读到这段原话（与听辨核验同一条展示链路）。
                self.assertEqual(json.loads(request('/data/restaurants.json')[2])[0]['review'], 'Actual words')
                withdraw = dict(self.body('pending'), expectedVersion=published['version'],
                                verification=dict(method='text-transcript', confirmed=True))
                self.assertEqual(request(route, {'Content-Type': 'application/json'}, 'POST', json.dumps(withdraw))[0], 200)
                self.assertEqual(json.loads(request('/data/restaurants.json')[2])[0]['review'], '')
                self.assertEqual(request(f'/api/restaurants/{OTHER}/overall-review/media/audio')[0], 404)
                self.assertEqual(request(route + '/media/../../audio.wav')[0], 404)
            finally:
                httpd.shutdown()
                httpd.server_close()
                worker.join()


if __name__ == '__main__':
    unittest.main()
