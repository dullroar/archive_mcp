"""Optional private, content-addressed extraction pages. No trust in progress receipts."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

import archives
import extraction
import intake
from intake import require
import mcp_fs_policy as fs

LIFETIME = 24 * 3600
MAX_PLAN = 128 * 1024**2
MAX_PAGE = 395000


def binding(items, routes, selected):
    paths = [intake.source(item) for item in items]
    return intake.identity([fs.VERSION, fs.selection_options(), str(intake.output()), items,
                            routes, selected, [(str(p), intake.revision(p)) for p in paths]])


def write(path, data):
    with path.open('xb') as stream:
        stream.write(data)
    return hashlib.sha256(data).hexdigest()


def read(path, expected):
    fs.check(path)
    require(intake.plain(path).st_nlink == 1 and path.is_file(), 'cache_changed')
    with path.open('rb') as stream:
        data = stream.read(MAX_PAGE + 1)
    require(len(data) <= MAX_PAGE and hashlib.sha256(data).hexdigest() == expected, 'cache_changed')
    return json.loads(data)


def prepare(items, routes=False, selected=None):
    """Store a bounded plan once. Explicit opt-in because even a preview writes private evidence."""
    root = intake.output()
    request = binding(items, routes, selected)
    hashes = {}
    plan = extraction.build(items, routes, selected, hashes=hashes)
    require(request == binding(items, routes, selected), 'source_changed')
    rows = plan.pop('rows')
    index = dict(request=request, expires=int(time.time()) + LIFETIME, sources=hashes,
                 plan=plan, total=len(rows), pages=[])
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp) / 'pages'
        stage.mkdir(mode=0o700)
        size = 0
        page = []
        length = 2
        for row in rows:
            line = json.dumps(row, separators=(',', ':')).encode()
            require(len(line) + 2 <= MAX_PAGE, 'row_limit')
            if len(page) == intake.PAGE or length + len(line) + 1 > MAX_PAGE:
                index['pages'].append(write(stage / str(len(index['pages'])), b'[' + b','.join(page) + b']'))
                page, length = [], 2
            size += len(line) + 3
            require(size <= MAX_PLAN, 'plan_limit')
            page.append(line)
            length += len(line) + 1
        if page or not rows:
            index['pages'].append(write(stage / str(len(index['pages'])), b'[' + b','.join(page) + b']'))
        data = json.dumps(index, sort_keys=True).encode()
        require(len(data) <= MAX_PAGE, 'plan_limit')
        plan_id = write(stage / 'index', data)
        target = root / ('plan-' + plan_id)
        fs.check(target, output=True)
        if not os.path.lexists(target):
            if os.name == 'nt':
                os.rename(stage, target)
            else:
                fs.publish(stage, target)
    return plan_id


def load(items, plan_id, routes, selected):
    require(re.fullmatch('[0-9a-f]{64}', plan_id), 'invalid_plan')
    folder = intake.locate(intake.output(), 'plan-' + plan_id)
    index = read(folder / 'index', plan_id)
    require(index['expires'] > time.time(), 'expired_plan')
    require(index['request'] == binding(items, routes, selected), 'stale_plan')
    return folder, index


def page(items, routes=False, selected=None, cursor=None):
    if cursor is None:
        plan_id = prepare(items, routes, selected)
        number = 0
    else:
        require(re.fullmatch('[0-9a-f]{64}[.][0-9]{1,5}', cursor), 'invalid_cursor')
        plan_id, offset = cursor.split('.')
        number = int(offset)
    folder, index = load(items, plan_id, routes, selected)
    require(number < len(index['pages']), 'invalid_cursor')
    rows = read(folder / str(number), index['pages'][number])
    next_page = f'{plan_id}.{number + 1}' if number + 1 < len(index['pages']) else None
    return dict(**index['plan'], plan_id=plan_id, rows=rows, total=index['total'],
                expires=index['expires'], next_cursor=next_page)


def run(items, plan_id, token, routes=False, selected=None, action='apply', batch_size=archives.MAX_ENTRIES):
    folder, index = load(items, plan_id, routes, selected)
    plan = index['plan']
    require(plan['token'] == token and plan['folder'] == 'job-' + token[:24], 'plan_changed')
    require(action in ('apply', 'verify', 'progress') and 0 < batch_size <= archives.MAX_ENTRIES, 'selection')
    require(not plan['rejected'], 'rejected_entries')
    rows = []
    size = 0
    for i, checksum in enumerate(index['pages']):
        chunk = read(folder / str(i), checksum)
        size += sum(len(json.dumps(row, separators=(',', ':'))) + 3 for row in chunk)
        require(size <= MAX_PLAN and len(rows) + len(chunk) <= archives.MAX_ENTRIES, 'plan_limit')
        rows.extend(chunk)
    require(len(rows) == index['total'], 'cache_changed')
    root = intake.output()
    sources = [[item, index['sources'][item['id']]] for item in items]
    paths = [str(intake.source(i)) for i in items]
    require(token == intake.identity(['extract-v2', str(root), paths, sources, rows]), 'cache_changed')
    completed = 0
    for row in rows:
        for part in row['destination'].split('/'):
            intake.component(part)
        path = root / plan['folder'] / row['destination']
        fs.check(path, output=True)
        if action == 'progress' and os.path.lexists(path):
            info = intake.plain(path)
            require(path.is_dir() == row['directory'] and (row['directory'] or
                    (info.st_nlink == 1 and intake.digest(path) == row['sha256'])), 'modified_copy')
            completed += 1
    if action == 'progress':
        return dict(status='progress', completed=completed, remaining=len(rows) - completed, total=len(rows))
    for item, expected in sources:
        require(intake.digest(intake.source(item)) == expected, 'source_changed')
    plan['rows'] = rows
    result = extraction._apply(items, plan, token, routes, action == 'verify', batch_size,
                               expected=index['sources'])
    require(index['request'] == binding(items, routes, selected), 'source_changed')
    return dict(result, total=len(rows), plan_id=plan_id)
