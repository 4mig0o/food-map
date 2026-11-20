"""Bounded media transport retries; diagnostics never contain signed URLs or cookies."""
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from analysis_jobs import AnalysisCancelled

try:
    import requests
except ImportError:
    requests = None

DOWNLOAD_VERSION = 'cdn-fallback-2-size-aware-deadline'
BASE_TRANSFER_SECONDS = 120
MAX_TRANSFER_SECONDS = 900
MIN_EXPECTED_BYTES_PER_SECOND = 512 * 1024
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36',
    'Referer': 'https://www.bilibili.com/',
    'Accept': '*/*',
    'Accept-Encoding': 'identity',
}


def error_code(error):
    status = getattr(getattr(error, 'response', None), 'status_code', None) or getattr(error, 'code', None)
    if isinstance(status, int):
        return f'http-{status}'
    name = type(error).__name__.lower()
    text = str(error).lower()
    if 'timeout' in name or 'timed out' in text:
        return 'timeout'
    if 'ssl' in name or 'certificate' in text:
        return 'tls-error'
    if 'getaddrinfo' in text or 'name resolution' in text:
        return 'dns-error'
    if 'chunked' in name or 'incompleteread' in text:
        return 'incomplete-transfer'
    return 'connection-error' if 'connection' in name else 'io-error'


def transfer_budget(expected_bytes):
    """Large HD streams may make steady progress for longer than two minutes."""
    if expected_bytes is None:
        return BASE_TRANSFER_SECONDS
    return min(MAX_TRANSFER_SECONDS, max(BASE_TRANSFER_SECONDS,
        expected_bytes / MIN_EXPECTED_BYTES_PER_SECOND + 30))


def download(url, path, cancel_event=None, validator=None, diagnostic=None, backup_urls=None):
    path = Path(path)
    info = diagnostic if diagnostic is not None else {}
    info.clear()
    info.update(version=DOWNLOAD_VERSION, code='no-stream-url', attempts=[])
    urls = []
    for value in [url, *(backup_urls if isinstance(backup_urls, (list, tuple)) else [])]:
        if not isinstance(value, str) or not value:
            continue
        parsed = urlparse(value)
        if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
            continue
        if value not in urls:
            urls.append(value)
    urls = urls[:3]
    if not urls:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.part')
    routes = [(value, 'direct', index) for index, value in enumerate(urls)]
    if requests is not None and requests.utils.get_environ_proxies(url):
        routes.append((urls[0], 'configured-proxy', 0))
    started = time.monotonic()
    deadline_seconds = BASE_TRANSFER_SECONDS

    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise AnalysisCancelled('Media download cancelled')

    try:
        for address, route, index in routes[:4]:
            check_cancelled()
            if time.monotonic() - started >= deadline_seconds:
                info['code'] = 'timeout'
                break
            attempt = dict(host=urlparse(address).hostname, route=route, sourceIndex=index, bytesRead=0)
            info['attempts'].append(attempt)
            response = session = None
            try:
                if requests is not None:
                    session = requests.Session()
                    session.trust_env = route != 'direct'
                    response = session.get(address, headers=HEADERS, timeout=(8, 20), stream=True)
                    attempt['httpStatus'] = response.status_code
                    response.raise_for_status()
                    chunks = response.iter_content(chunk_size=65536)
                else:
                    response = urlopen(Request(address, headers=HEADERS), timeout=20)
                    attempt['httpStatus'] = response.status
                    chunks = iter(lambda: response.read(65536), b'')
                length = response.headers.get('Content-Length')
                expected = int(length) if length is not None else None
                if expected is not None and expected < 0:
                    raise ValueError('Invalid content length')
                deadline_seconds = max(deadline_seconds, transfer_budget(expected))
                attempt.update(expectedBytes=expected, deadlineSeconds=round(deadline_seconds, 3))
                with temporary.open('wb') as handle:
                    for chunk in chunks:
                        check_cancelled()
                        if time.monotonic() - started >= deadline_seconds:
                            raise TimeoutError('Media transfer deadline exceeded')
                        if chunk:
                            handle.write(chunk)
                            attempt['bytesRead'] += len(chunk)
                if expected is not None and expected != attempt['bytesRead']:
                    attempt['code'] = 'incomplete-transfer'
                elif attempt['bytesRead'] <= 1024:
                    attempt['code'] = 'payload-too-small'
                elif validator and not validator(temporary):
                    attempt['code'] = 'decode-validation-failed'
                else:
                    temporary.replace(path)
                    attempt['code'] = 'ok'
                    info.update(code='ok', selectedSourceIndex=index, route=route, bytesRead=attempt['bytesRead'])
                    return True
            except AnalysisCancelled:
                info['code'] = 'cancelled'
                raise
            except Exception as error:
                attempt.update(code=error_code(error), errorType=type(error).__name__)
            finally:
                if response is not None:
                    response.close()
                if session is not None:
                    session.close()
                if temporary.exists():
                    temporary.unlink(missing_ok=True)
            info['code'] = attempt['code']
            if attempt['code'] in ('http-412', 'http-429'):
                info['riskControl'] = True
                break
        return False
    finally:
        info['elapsedSeconds'] = round(time.monotonic() - started, 3)
