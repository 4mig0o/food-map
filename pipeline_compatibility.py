"""Exact, audited compatibility for transport-only changes, not extraction changes."""
import hashlib
import json
from pathlib import Path


def pipeline_hash(path):
    path = Path(path)
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        record = json.loads(path.with_name('data').joinpath('transport-cache-compatibility.json').read_text(encoding='utf-8'))
        if record.get('currentPipelineSha256') == actual and record.get('scope') == 'transport-only':
            previous = record.get('compatiblePipelineSha256', '')
            if len(previous) == 64 and all(c in '0123456789abcdef' for c in previous):
                return previous
    except (OSError, ValueError, TypeError):
        pass
    return actual
