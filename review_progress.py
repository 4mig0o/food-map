"""Persistent review completion, independent of published map data."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from analysis_jobs import AnalysisJobManager

SEEDS = ('BV14XtredEze','BV1hP4y1e7Hh','BV1nCULYzEcr','BV1ww4m1i7rw','BV1vJ4m1G7C3')

def read(root):
    path = Path(root) / 'data/dish-review-progress.json'
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}

def completed(root, video_id):
    return read(root).get(video_id, {}).get('state') == 'completed'

def record(root, restaurant, state, version):
    root = Path(root)
    data = read(root)
    vid = restaurant['sourceVideoId']
    old = data.get(vid, {})
    if old.get('state') == state:
        return old
    stamp = datetime.now(timezone.utc).isoformat()
    snapshot = {'restaurant': restaurant, 'before': old, 'at': stamp}
    key = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    AnalysisJobManager._write(root / 'data/review-samples' / (vid + '-' + key[:16] + '.json'), snapshot)
    data[vid] = {'state': state, 'completedAt': stamp if state == 'completed' else None,
                 'dishVersion': version, 'revision': key, 'snapshot': key[:16]}
    path = root / 'data/dish-review-progress.json'
    if path.exists():
        backup = root / 'data/backups' / ('review-progress-' + key[:16] + '.json')
        AnalysisJobManager._write(backup, read(root))
    AnalysisJobManager._write(path, data)
    return data[vid]

if __name__ == '__main__':
    root = Path(__file__).resolve().parent
    for row in json.loads((root / 'data/restaurants.json').read_text(encoding='utf-8-sig')):
        if row.get('sourceVideoId') in SEEDS:
            record(root, row, 'completed', hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest())
