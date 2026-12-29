"""Local-only source authorization, inventories and occurrence evidence."""
import hashlib
import json
import os
import re
import stat
from itertools import islice
from pathlib import Path

PAGE = 200
MAX_INPUTS = 10000
MAX_DEPTH = 64
MAX_BYTES = 64 * 1024**3
BLOCK = 1024**2
RECALL = 0x1000 | 0x40000 | 0x400000
REPARSE = 0x400


class Rejected(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Rejected(code)


def error(exc):
    if isinstance(exc, Rejected):
        return str(exc)
    if isinstance(exc, PermissionError):
        return 'permission_denied'
    if isinstance(exc, FileNotFoundError):
        return 'missing'
    return 'unreadable'


def component(name):
    require(isinstance(name, str) and name and len(name.encode('utf8')) <= 240
            and not re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
            and not name.endswith((' ', '.'))
            and not re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]',
                                 name.split('.')[0].rstrip(), re.I), 'unsafe_path')
    return name


def plain(path):
    info = path.lstat()
    attrs = getattr(info, 'st_file_attributes', 0)
    require(not attrs & RECALL, 'placeholder')
    require(not attrs & REPARSE and not stat.S_ISLNK(info.st_mode), 'link')
    require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), 'special')
    return info


def directory(value):
    path = Path(value)
    require(path.is_absolute(), 'invalid_root')
    plain(path)
    require(path.is_dir(), 'invalid_root')
    return path.resolve(strict=True)


def roots():
    raw = json.loads(os.environ.get('ARCHIVE_INPUT_ROOTS', '{}'))
    require(isinstance(raw, dict) and 0 < len(raw) <= 16, 'invalid_roots')
    require(all(re.fullmatch('[a-z][a-z0-9_]{0,31}', k) and isinstance(v, str)
                for k, v in raw.items()), 'invalid_roots')
    return {k: directory(v) for k, v in raw.items()}


def output():
    path = directory(os.environ.get('ARCHIVE_OUTPUT_ROOT', ''))
    for source in roots().values():
        require(not path.is_relative_to(source) and not source.is_relative_to(path), 'overlap')
    return path


def locate(base, name):
    path = base
    for part in name.split('/'):
        path /= component(part)
        plain(path)
        require(path.resolve(strict=True).is_relative_to(base), 'escape')
    return path


def source(item):
    base = roots().get(item['root'])
    require(base is not None, 'unknown_root')
    return locate(base, item['path'])


def revision(path):
    info = plain(path)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def digest(path):
    before = revision(path)
    require(path.is_file() and before[2] <= MAX_BYTES, 'file_limit')
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(BLOCK), b''):
            require(f.tell() <= MAX_BYTES, 'file_limit')
            h.update(block)
        require(f.tell() == before[2] and before == revision(path), 'changed')
    return h.hexdigest()


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def manifest(items, start=0, previous=None, hashes=False):
    """Page exact names. Each supplied ID must occur once in the selection."""
    require(len(items) <= MAX_INPUTS and 0 <= start <= len(items), 'selection_limit')
    require(len({i['id'] for i in items}) == len(items), 'duplicate_id')
    rows = []
    for item in items[start:start + PAGE]:
        row = {'id': item['id']}
        try:
            path = source(item)
            version = revision(path)
            require(path.is_file(), 'not_file')
            row.update(size=version[2], modified_ns=version[3], status='ok')
            if hashes:
                row['sha256'] = digest(path)
            row['revision'] = identity([item, version, row.get('sha256')])
            if previous and item['id'] in previous and previous[item['id']] != row['revision']:
                row['status'] = 'changed'
        except (OSError, ValueError) as exc:
            row['status'] = error(exc)
        rows.append(row)
    end = start + len(rows)
    return {'rows': rows, 'next': end if end < len(items) else None, 'manifest': identity(items)}


def walk(root, directory_name, after='', limit=PAGE):
    """Resume in lexical tuple order. Revisit parents, never follow links."""
    base = roots().get(root)
    require(base is not None, 'unknown_root')
    folder = locate(base, directory_name) if directory_name else base
    cursor = tuple(after.split('/')) if after else ()
    rows = []
    budget = MAX_INPUTS

    def visit(parent, depth):
        nonlocal budget
        require(depth <= MAX_DEPTH, 'depth_limit')
        with os.scandir(parent) as stream:
            entries = sorted(e.name for e in islice(stream, budget + 1))
        require(len(entries) <= budget, 'directory_limit')
        budget -= len(entries)
        for name in entries:
            child = parent / name
            parts = child.relative_to(base).parts
            if parts < cursor and parts != cursor[:len(parts)]:
                continue
            rel = '/'.join(parts)
            row = {'id': identity([root, rel]), 'root': root, 'path': rel}
            try:
                component(name)
                info = plain(child)
                if stat.S_ISDIR(info.st_mode):
                    yield from visit(child, depth + 1)
                    continue
                row.update(status='ok', size=info.st_size, modified_ns=info.st_mtime_ns)
            except (OSError, ValueError) as exc:
                if isinstance(exc, Rejected) and str(exc) == 'directory_limit':
                    raise
                row['status'] = error(exc)
            if parts > cursor:
                yield row

    rows = list(islice(visit(folder, 0), limit + 1))
    return {'rows': rows[:limit], 'next': rows[limit - 1]['path'] if len(rows) > limit else None}


def duplicates(rows):
    groups = {}
    for row in rows:
        if row.get('status') == 'ok' and row.get('size') and row.get('sha256'):
            groups.setdefault((row['size'], row['sha256']), []).append(row)
    return [{'size': size, 'sha256': sha, 'locations': copies,
             'logical_repeat_bytes': size * (len(copies) - 1), 'reclaimable_bytes': None}
            for (size, sha), copies in groups.items() if len(copies) > 1]
