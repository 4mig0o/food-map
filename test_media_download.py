import hashlib
import itertools
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import media_download as media
from pipeline_compatibility import pipeline_hash
from analysis_jobs import AnalysisCancelled
from run_missing_dish_batches import select_targets
import video_analyzer

PRIMARY = 'https://primary.bilivideo.com/video?secret=do-not-log'
BACKUP = 'https://backup.bilivideo.com/video?secret=do-not-log'


class Response:
    def __init__(self, chunks=None, status=200, length='2048'):
        self.status_code = status
        self.headers = {'Content-Length': length}
        self.chunks = chunks if chunks is not None else [b'x' * 2048]
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise media.requests.HTTPError('safe fixture failure', response=self)

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses):
        self.responses = responses
        self.trust_env = True
        self.closed = False

    def get(self, address, **kwargs):
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


class MediaDownloadTests(unittest.TestCase):
    def run_download(self, responses, validator=None):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'video.m4s'
            target.write_bytes(b'old-media')
            report = {}
            session = Session(responses)
            with patch.object(media.requests, 'Session', return_value=session), patch.object(media.requests.utils, 'get_environ_proxies', return_value={}):
                success = media.download(PRIMARY, target, validator=validator, diagnostic=report, backup_urls=[BACKUP])
            return success, target.read_bytes(), report, session, target.with_suffix('.m4s.part').exists()

    def test_connect_failure_uses_backup(self):
        success, data, report, session, part = self.run_download([media.requests.ConnectionError(PRIMARY), Response()])
        self.assertTrue(success)
        self.assertEqual(len(data), 2048)
        self.assertEqual(report['selectedSourceIndex'], 1)
        self.assertNotIn('do-not-log', json.dumps(report))
        self.assertTrue(session.closed)
        self.assertFalse(part)

    def test_midstream_failure_restarts_from_backup(self):
        first = Response([b'bad-prefix', media.requests.exceptions.ChunkedEncodingError('broken transfer')])
        success, data, report, _, _ = self.run_download([first, Response()])
        self.assertTrue(success)
        self.assertEqual(data, b'x' * 2048)
        self.assertEqual(report['attempts'][0]['code'], 'incomplete-transfer')
        self.assertTrue(first.closed)

    def test_short_content_and_decode_failure_keep_original(self):
        success, data, report, _, part = self.run_download([Response(length='9999'), Response()], validator=lambda _: False)
        self.assertFalse(success)
        self.assertEqual(data, b'old-media')
        self.assertEqual(report['attempts'][0]['code'], 'incomplete-transfer')
        self.assertEqual(report['code'], 'decode-validation-failed')
        self.assertFalse(part)

    def test_risk_control_stops_without_next_request(self):
        for status in (412, 429):
            success, data, report, _, _ = self.run_download([Response(status=status), Response()])
            self.assertFalse(success)
            self.assertEqual(len(report['attempts']), 1)
            self.assertTrue(report['riskControl'])
            self.assertEqual(data, b'old-media')

    def test_cancellation_is_propagated_and_keeps_original(self):
        event = threading.Event()
        event.set()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'video.m4s'
            target.write_bytes(b'old-media')
            with self.assertRaises(AnalysisCancelled):
                media.download(PRIMARY, target, event)
            self.assertEqual(target.read_bytes(), b'old-media')

    def test_large_transfer_can_finish_after_two_minutes(self):
        # Scale the bandwidth floor so this small fixture represents a large HD
        # response; no real wait, network, or large disk allocation is needed.
        with patch.object(media, 'MIN_EXPECTED_BYTES_PER_SECOND', 16), patch.object(
                media.time, 'monotonic', side_effect=[0, 0, 125, 126]):
            success, data, report, _, part = self.run_download([Response()])
        self.assertTrue(success)
        self.assertEqual(data, b'x' * 2048)
        self.assertEqual(report['attempts'][0]['deadlineSeconds'], 158)
        self.assertFalse(part)

    def test_extended_transfer_still_has_a_hard_deadline(self):
        clock = itertools.chain([0, 0, 181], itertools.repeat(182))
        with patch.object(media, 'MIN_EXPECTED_BYTES_PER_SECOND', 1), patch.object(
                media, 'MAX_TRANSFER_SECONDS', 180), patch.object(
                media.time, 'monotonic', side_effect=clock):
            success, data, report, _, part = self.run_download([Response()])
        self.assertFalse(success)
        self.assertEqual(data, b'old-media')
        self.assertEqual(report['code'], 'timeout')
        self.assertFalse(part)

    def test_small_or_unknown_length_keeps_short_budget(self):
        self.assertEqual(media.transfer_budget(None), 120)
        self.assertEqual(media.transfer_budget(2048), 120)
        self.assertEqual(media.transfer_budget(1024 ** 3), 900)

    def test_exact_compatibility_not_applied_to_future_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'video_analyzer.py'
            path.write_bytes(b'transport-only fixture')
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            (path.parent / 'data').mkdir()
            (path.parent / 'data/transport-cache-compatibility.json').write_text(json.dumps({
                'scope': 'transport-only', 'currentPipelineSha256': actual, 'compatiblePipelineSha256': 'a' * 64}))
            self.assertEqual(pipeline_hash(path), 'a' * 64)
            path.write_bytes(b'extraction changed')
            self.assertEqual(pipeline_hash(path), hashlib.sha256(path.read_bytes()).hexdigest())

    def test_stream_metadata_keeps_backup_urls(self):
        page = 'window.__playinfo__=' + json.dumps({'data': {'cid': 123, 'dash': {
            'video': [{'id': 32, 'width': 480, 'height': 852, 'baseUrl': PRIMARY, 'backupUrl': [BACKUP]}],
            'audio': [{'baseUrl': PRIMARY, 'backup_url': [BACKUP]}]}}}) + '</script>'
        streams = video_analyzer.media_streams(page)
        self.assertEqual(streams['videoBackupUrls'], [BACKUP])
        self.assertEqual(streams['audioBackupUrls'], [BACKUP])

    def test_retry_only_selected_failures_never_completed_or_valid_stores(self):
        report = {'restaurants': [
            {'id': 'reviewed', 'reviewState': 'completed', 'analysisValid': False},
            {'id': 'cached', 'analysisValid': True},
            {'id': 'active', 'analysisValid': False, 'status': 'analyzing'},
            {'id': 'pending'}, {'id': 'retry'}, {'id': 'deferred'}]}
        previous = {'results': [{'id': key, 'status': 'partial'} for key in ('reviewed', 'cached', 'retry', 'deferred')]}
        targets, deferred = select_targets(report, previous, ('reviewed', 'cached', 'retry'))
        self.assertEqual([row['id'] for row in targets], ['retry', 'pending'])
        self.assertEqual(set(deferred), {'deferred'})


if __name__ == '__main__':
    unittest.main()
