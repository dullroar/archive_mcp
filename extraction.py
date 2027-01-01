"""MCP-16. Recompute approved plans. Publish verified derivatives without replacement."""
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path

import mcp_fs_policy as fs
import archives
from intake import digest, identity, output, plain, require, source

MAX_PARTS = 32


def path_key(text):
    return unicodedata.normalize('NFC', text).casefold()


def destinations(rows):
    used = set()
    dirs = {}
    # Map an entire top-level project as one group if it exceeds the
    # portable budget. Record every original path and directory in the ledger.
    def project(r):
        return (r['source_id'], identity(r['chain']), r['name'].split('/')[0])

    long = {project(r) for r in rows if len(r['name'].encode()) > 120}
    for row in rows:
        if row['status'] != 'ok':
            continue
        scope = identity([row['source_id'], row['outer_sha256'], row['chain']])[:16]
        parts = row['name'].rstrip('/').split('/')
        if project(row) in long:
            parts = ['tree-' + identity(project(row))[:16], row['id'][:16] + Path(parts[-1]).suffix[:12]]
        mapped = [scope]
        for i, part in enumerate(parts):
            folder = i < len(parts) - 1 or row['directory']
            key = (scope, *parts[:i + 1])
            if folder and key in dirs:
                mapped.append(dirs[key])
                continue
            candidate = part
            if (len(part.encode()) > 96 or re.search(r'~\d+', part)
                    or path_key('/'.join(mapped + [part])) in used):
                candidate = identity([key, row['id']])[:24] + Path(part).suffix[:12]
            new = path_key('/'.join(mapped + [candidate]))
            require(new not in used, 'collision')
            used.add(new)
            if folder:
                dirs[key] = candidate
            mapped.append(candidate)
        row['destination'] = '/'.join(mapped)


def recovery_suffixes(items, routes, selected, spaces, periods):
    if not (spaces or periods):
        return {}
    require(spaces != periods and len(items) == 1 and selected and not routes, 'selection')
    return dict.fromkeys(selected, '.' if periods else ' ')


def build(items, routes=False, selected=None, *, hashes=None, recover_album_spaces=False,
          recover_album_periods=False):
    require(0 < len(items) <= MAX_PARTS and len({i['id'] for i in items}) == len(items), 'selection')
    endings = recovery_suffixes(items, routes, selected, recover_album_spaces, recover_album_periods)
    budget = {'entries': archives.MAX_ENTRIES, 'bytes': archives.MAX_EXPANDED}
    rows, sources = [], []
    for item in items:
        result = archives.visit(item, 'routes' if routes else 'hash', deep=routes, budget=budget,
                                album_suffixes=endings)
        sources.append([item, result['sha256']])
        if hashes is not None:
            hashes[item['id']] = result['sha256']
        rows.extend(result['rows'])
    if selected is not None:
        ids = set(selected)
        rows = [r for r in rows if r['id'] in ids]
        require(len(rows) == len(ids) == len(selected) > 0, 'selection')
    if endings:
        for row in rows:
            if row['status'] == 'ok':
                require(row.get('crc32_verified') and row.get('recovery_reason'), 'unverified_member')
                row['destination'] = 'member-' + row['id'] + '.bin'
    else:
        destinations(rows)
    base = output()
    origins = [source(i) for i in items]
    tag = identity(['extract-v2', str(base), list(map(str, origins)), sources, rows])
    folder = base / ('job-' + tag[:24])
    require(not any(p.is_relative_to(folder) for p in origins), 'overlap')
    for row in rows:
        if row['status'] == 'ok':
            fs.check(folder / row['destination'], output=True)
    return {'token': tag, 'rows': rows, 'rejected': sum(r['status'] != 'ok' for r in rows),
            'bytes': sum(r['size'] for r in rows if r['status'] == 'ok'),
            'folder': 'job-' + tag[:24]}


def checked(parent, name, folder, create, names=None):
    """Require the literal spelling on disk, including on NTFS with 8.3 enabled."""
    path = parent / name
    if folder and create:
        try:
            path.mkdir(mode=0o700)
            if names is not None and parent in names:
                names[parent].add(name)
        except FileExistsError:
            pass
    try:
        info = plain(path)
    except FileNotFoundError:
        require(create and not folder, 'missing_output')
        return path, False
    if names is None:
        require(any(entry.name == name for entry in parent.iterdir()), 'alias_collision')
    else:
        # Cache literal directory names only during this pass. Always lstat each path.
        if parent not in names:
            names[parent] = {entry.name for entry in parent.iterdir()}
        require(name in names[parent], 'alias_collision')
    require(folder == path.is_dir() and (folder or info.st_nlink == 1), 'collision')
    return path, True


def publish(parent, name, expected, writer):
    """Publish atomically without replacing existing files."""
    with tempfile.NamedTemporaryFile(dir=parent, delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            writer(tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            stage.unlink()
            raise
    try:
        require(digest(stage) == expected, 'readback')
        require(not checked(parent, name, False, True)[1], 'collision')
        fs.publish(stage, parent / name)
    finally:
        stage.unlink(missing_ok=True)


def apply(items, token, routes=False, selected=None, verify=False, limit=None, *,
          recover_album_spaces=False, recover_album_periods=False):
    plan = build(items, routes, selected, recover_album_spaces=recover_album_spaces,
                 recover_album_periods=recover_album_periods)
    endings = recovery_suffixes(items, routes, selected, recover_album_spaces, recover_album_periods)
    return _apply(items, plan, token, routes, verify, limit, album_suffixes=endings)


def _apply(items, plan, token, routes, verify, limit, *, expected=None, album_suffixes=None):
    names = {}
    require(plan['token'] == token, 'plan_changed')
    require(not plan['rejected'], 'rejected_entries')
    base = output()
    if os.name == 'nt':
        # Use extended paths only after resolving the trusted local directory.
        require(len(base.drive) == 2, 'local_volume_required')
        base = Path('\\\\?\\' + str(base))
    parent, _ = checked(base, plan['folder'], True, not verify)
    wanted = {row['id']: row for row in plan['rows']}
    completed = 0
    remaining = 0
    written = 0

    def handle(current, zf, info):
        nonlocal completed, remaining, written
        if current['id'] not in wanted:
            return
        row = wanted.pop(current['id'])
        require(current['status'] == 'ok' and all(row[k] == current[k] for k in
                ('name', 'size', 'index', 'directory', 'outer_sha256', 'chain')), 'source_changed')
        components = row['destination'].split('/')
        folder = parent
        for part in components[:-1]:
            folder, _ = checked(folder, part, True, not verify, names)
        name = components[-1]
        dest, exists = checked(folder, name, row['directory'], not verify, names)
        if not exists:
            if limit is not None and written >= limit:
                remaining += 1
                return
            require(shutil.disk_usage(folder).free >= row['size'], 'disk_full')
            publish(folder, name, row['sha256'], lambda f: archives.consume(zf, info, f))
            written += 1
        if not row['directory']:
            require(dest.stat().st_size == row['size'] and digest(dest) == row['sha256'], 'modified_copy')
        completed += 1

    for item in items:
        result = archives.visit(item, 'routes' if routes else 'list', callback=handle, deep=routes,
                                album_suffixes=album_suffixes)
        if expected is not None:
            require(result['sha256'] == expected[item['id']], 'source_changed')
    require(not wanted, 'source_changed')
    if not remaining:
        # The ledger is an output only. A retry never trusts it as an input.
        data = b''.join((json.dumps(r, sort_keys=True) + '\n').encode() for r in plan['rows'])
        import hashlib
        expected = hashlib.sha256(data).hexdigest()
        ledger, exists = checked(parent, 'ledger.jsonl', False, not verify)
        if not exists:
            publish(parent, ledger.name, expected, lambda f: f.write(data))
        require(digest(ledger) == expected, 'ledger_changed')
    return {'verified': completed, 'remaining': remaining, 'folder': plan['folder'],
            'token': token, 'status': 'paused' if remaining else 'verified'}
