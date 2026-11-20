"""Re-run evidence extraction/ranking from complete local scans; never publish."""
import argparse
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path

from analysis_jobs import AnalysisJobManager
from dish_context import CONTEXT_RULES_VERSION
from dish_evidence import reconcile_subtitle_ocr_name_variants, merge_ambiguous_ocr_name_variants
from dish_images import LocalFrameScorer, select_presentation_images
from review_progress import completed
from video_analyzer import (ANALYSIS_VERSION, analysis_fingerprint, candidates_from_text,
                            scaled_frame_height, prepare_subtitle_candidate_for_review,
                            normalize_dish_name, is_location_name_candidate)


def derive(data, video_id, profiles):
    """Use the same extraction, reconciliation and selection functions as run_media."""
    visual = [{**line, 'time': item.get('time'), 'image': item.get('image', ''),
               'source': 'ocr', 'frameHeight': scaled_frame_height(data.get('media', {}))}
              for item in data['ocr']['items'] for line in item.get('subtitleLines', [])]
    transcript = data.get('transcript') or {}
    extracted = candidates_from_text(transcript.get('text', ''), visual, data['screenshots'],
                                    transcript.get('segments', []),
                                    data.get('subtitle', {}).get('cues', []) if data.get('subtitle', {}).get('usableForDishes') else [], True)
    candidates, conflicts = reconcile_subtitle_ocr_name_variants(extracted['candidates'])
    normalized = unconfirmed = 0
    for row in candidates:
        if 'bilibili-subtitle' in row.get('evidenceSource', '') and not row.get('subtitleOcrMismatch'):
            status = prepare_subtitle_candidate_for_review(row, visual)
            normalized += status == 'normalized'
            unconfirmed += status == 'none'
    candidates = select_presentation_images(candidates, data['frameTimes'], profiles)
    candidates, merged = merge_ambiguous_ocr_name_variants(candidates)
    kept, rejected = [], []
    for row in candidates:
        if normalize_dish_name(row['name']) == normalize_dish_name(data.get('fields', {}).get('name', '')):
            rejected.append({'name': row['name'], 'reason': 'store-name-not-dish'})
        elif is_location_name_candidate(row['name'], data.get('fields', {})):
            rejected.append({'name': row['name'], 'reason': 'location-name-not-dish'})
        else:
            key = row.get('dedupKey') or f"{row.get('baseName', row['name'])}|{row.get('variant', '')}"
            row['candidateId'] = hashlib.sha256(f'{video_id}\0{key}'.encode()).hexdigest()[:20]
            kept.append(row)
    audit = {**extracted['candidateAudit'], 'accepted': len(kept), 'excludedSmallOcrLines': 0,
             'subtitleNameNormalizations': normalized, 'subtitleOcrUnconfirmed': unconfirmed,
             'ocrNameConflicts': conflicts + merged}
    audit['rejected'] = [*audit.get('rejected', []), *rejected]
    if conflicts + merged:
        audit['status'] = 'review-required'
    return {**data, 'dishCandidates': kept, 'candidateAudit': audit,
            'filteredMentions': [*extracted.get('filteredMentions', []), *rejected],
            'speechClues': extracted.get('speechClues', []), 'contextRulesVersion': CONTEXT_RULES_VERSION}


def counts(data):
    rows = data.get('dishCandidates', [])
    return {'candidates': sum(r.get('reviewTier') != 'clue' and not r.get('contextUncertain') for r in rows),
            'clues': sum(r.get('reviewTier') == 'clue' and not r.get('contextUncertain') for r in rows),
            'uncertain': sum(bool(r.get('contextUncertain')) for r in rows),
            'recommended': sum(bool(r.get('recommended')) for r in rows)}


def refresh(root, expected_fingerprint, video_ids=(), apply=False):
    root = Path(root).resolve()
    targets = {r['sourceVideoId'] for r in json.loads((root/'data/restaurants.json').read_text(encoding='utf-8-sig'))}
    if video_ids:
        targets &= set(video_ids)
    fingerprint = analysis_fingerprint(root)
    scorer = LocalFrameScorer(root)
    run = root/'work'/('image-quality-refresh-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    run.mkdir(parents=True)
    report = {'applied': apply, 'backup': str(run), 'version': ANALYSIS_VERSION, 'rows': []}
    for video_id in sorted(targets):
        path = root/'analysis-results'/(video_id+'.json')
        row = {'id': video_id}
        if completed(root, video_id):
            row['skipped'] = 'human-completed'
        elif not path.is_file():
            row['skipped'] = 'no-analysis'
        else:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if data.get('analysisVersion') == ANALYSIS_VERSION and data.get('analysisFingerprint') == fingerprint:
                row['skipped'] = 'already-current'
            elif (data.get('analysisFingerprint') != expected_fingerprint or not data.get('analysisComplete')
                  or not data.get('frameCoverage', {}).get('complete') or not data.get('ocr', {}).get('items')):
                row['skipped'] = 'requires-real-analysis'
            else:
                images = data.get('screenshots', [])
                safe = all((root/image).resolve().is_relative_to(root) and (root/image).is_file() for image in images)
                if not images or not safe or not data.get('frameTimes'):
                    row['skipped'] = 'missing-or-unsafe-frames'
                else:
                    work = root/'analysis-work'/video_id
                    if apply:
                        shutil.copy2(path, run/path.name)
                        if (work/'result.json').is_file():
                            shutil.copy2(work/'result.json', run/(video_id+'-work.json'))
                    profiles = scorer.score_frames(work, images)
                    result = derive(data, video_id, profiles)
                    result.update(analysisVersion=ANALYSIS_VERSION, analysisFingerprint=fingerprint,
                                  refreshMode='local-evidence-and-image-reextraction',
                                  qualityRefreshedAt=datetime.now().isoformat(timespec='seconds'))
                    result['analysisRevision'] = hashlib.sha256(json.dumps(
                        {'fingerprint': fingerprint, 'candidates': result['dishCandidates']},
                        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                    row.update(before=counts(data), after=counts(result))
                    if apply:
                        # Both files are derived caches. Backups above allow recovery if interrupted.
                        AnalysisJobManager._write(work/'result.json', result)
                        AnalysisJobManager._write(path, result)
                    row['state'] = 'refreshed' if apply else 'preview'
        report['rows'].append(row)
        AnalysisJobManager._write(run/'report.json', report)
        print(json.dumps(row, ensure_ascii=True), flush=True)
    print(str(run/'report.json'), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--expected-fingerprint', required=True)
    parser.add_argument('--video-id', action='append', default=[])
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    refresh(Path(__file__).resolve().parent, args.expected_fingerprint, args.video_id, args.apply)
