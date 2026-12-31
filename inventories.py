"""Read-only inventory cache for the current server process. No filesystem cache."""
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import archives
import intake
from intake import require
import mcp_fs_policy as fs

MAX_ROWS = 100000
MAX_REPORT = 56 << 20
SECONDS = 120
_lock = threading.Lock()
_cache = None


def failed(item, code):
    return dict(id=item['id'], format=None, compression=None, bytes=None, sha256=None, entries=0,
                expanded=0, rejected=0, complete=False, content_verified=False, reasons=[code])


def resolve(item):
    try:
        path = intake.source(item)
        fs.check(path, discover=True)
        require(path.is_file(), 'expected_file')
        return str(path), intake.revision(path), None
    except (ValueError, OSError) as exc:
        return None, None, intake.error(exc)


def _build(items, sources, hashes, options, deadline):
    reports, rows = [], []
    remaining = archives.MAX_EXPANDED
    capacity = MAX_REPORT
    for item, (path, revision, problem) in zip(items, sources, strict=True):
        if problem:
            reports.append(failed(item, problem))
            continue
        try:
            require(time.monotonic() < deadline, 'deadline')
            require(len(rows) < MAX_ROWS and capacity > 1024, 'inventory_limit')
            request = dict(item=item, path=path, hashes=hashes, expanded=remaining, options=options,
                           entries=min(archives.MAX_ENTRIES, MAX_ROWS - len(rows)), report_limit=capacity-1024)
            worker = Path(__file__).with_name('inventory_worker.py')
            result = subprocess.run([sys.executable, '-B', str(worker)],
                                    input=json.dumps(request).encode(), stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=max(.01, deadline-time.monotonic()))
            require(result.returncode == 0, 'worker_failure_or_limit')
            capacity -= len(result.stdout)
            require(capacity >= 0, 'report_limit')
            scanned = json.loads(result.stdout)
            require((path, revision, None) == resolve(item), 'source_changed')
            summary = scanned['archive']
            charged = max(summary['expanded'], summary.get('decoded_bytes', 0))
            remaining = max(0, remaining - charged)
            reports.append(summary)
            rows.extend(scanned['rows'])
        except subprocess.TimeoutExpired:
            reports.append(failed(item, 'deadline'))
        except (OSError, ValueError) as exc:
            reports.append(failed(item, intake.error(exc)))
    return reports, rows


def inventory(items, hashes=False, expected=None):
    global _cache
    require(items and len(items) <= 32 and len({item['id'] for item in items}) == len(items), 'selection')
    options = fs.selection_options()
    require(not options['allow_hydration'], 'no_hydration')
    deadline = time.monotonic() + SECONDS
    require(_lock.acquire(timeout=5), 'busy')
    try:
        sources = [resolve(item) for item in items]
        key = intake.identity([items, sources, hashes, options])
        if expected:
            require(_cache and _cache[0] == key and _cache[1] == expected and _cache[2] > time.monotonic(),
                    'stale_inventory')
            return _cache[3]
        _cache = None
        reports, rows = _build(items, sources, hashes, options, deadline)
        require(sources == [resolve(item) for item in items], 'source_changed')
        digest = intake.identity([key, reports, rows])
        result = dict(archives=reports, rows=rows, inventory_digest=digest,
                      complete=all(a['complete'] for a in reports),
                      content_verified=all(a['content_verified'] for a in reports),
                      errors=[dict(id=a['id'], error=a['reasons'][0]) for a in reports if not a['complete']])
        _cache = (key, digest, time.monotonic() + 900, result)
        return result
    finally:
        _lock.release()
