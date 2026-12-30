"""Local-only source authorization, inventories and occurrence evidence."""
import mcp_fs_policy as fs
import mcp_windows
import hashlib
import json
import os
import re
import stat
from itertools import islice
from pathlib import Path

PAGE = 200
VERIFY_PAGE = 300
MAX_INPUTS = 10000
MAX_DEPTH = 64
MAX_BYTES = 64 * 1024**3
BLOCK = 1024**2
REPARSE = 0x400


class Rejected(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Rejected(code)


def error(exc):
    if isinstance(exc, (Rejected, fs.Denied)):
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
    if attrs & REPARSE:
        require(mcp_windows.cloud(getattr(info, 'st_reparse_tag', 0)), 'link')
    require(not stat.S_ISLNK(info.st_mode), 'link')
    require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), 'special')
    return info


def directory(value):
    path = Path(value)
    require(path.is_absolute(), 'invalid_root')
    fs.check(path)
    plain(path)
    require(path.is_dir(), 'invalid_root')
    return path.resolve(strict=True)


def roots():
    if 'ARCHIVE_INPUT_ROOTS' not in os.environ:
        return {'default': Path.home()}
    raw = json.loads(os.environ.get('ARCHIVE_INPUT_ROOTS', '{}'))
    require(isinstance(raw, dict) and 0 < len(raw) <= 16, 'invalid_roots')
    require(all(re.fullmatch('[a-z][a-z0-9_]{0,31}', k) and isinstance(v, str)
                for k, v in raw.items()), 'invalid_roots')
    return {k: directory(v) for k, v in raw.items()}


def configured():
    inputs = list(roots().values()) if 'ARCHIVE_INPUT_ROOTS' in os.environ else None
    dest = os.environ.get('ARCHIVE_OUTPUT_ROOT')
    return inputs, [directory(dest)] if dest is not None else None


def output():
    inputs, outputs = configured()
    base, rel = fs.locate('.', roots=outputs, output=True)
    path = directory(base / rel)
    for src in inputs or []:
        require(not path.is_relative_to(src) and not src.is_relative_to(path), 'overlap')
    return path


def selection(root, name, discover=False):
    configured_roots = roots()
    if root == 'default':
        allowed = list(configured_roots.values()) if 'ARCHIVE_INPUT_ROOTS' in os.environ else None
    else:
        require(root in configured_roots, 'unknown_root')
        allowed = [configured_roots[root]]
    require('..' not in Path(name).parts, 'unsafe_path')
    base, rel = fs.locate(name or '.', roots=allowed, discover=discover)
    return base, locate(base, rel.as_posix()) if rel.parts else base


def locate(base, name):
    path = base
    for part in name.split('/'):
        path /= component(part)
        plain(path)
        require(path.resolve(strict=True).is_relative_to(base), 'escape')
    return path


def source(item):
    return selection(item.get('root', 'default'), item['path'])[1]


def relative_source(item):
    name = Path(item['path'])
    require(not name.anchor and name.parts and name.parts[0] != '~', 'unsafe_path')
    return source(item)


def read_status(exc):
    if isinstance(exc, fs.Denied) and exc.code == 'hydration_required':
        return 'online_only'
    if isinstance(exc, FileNotFoundError):
        return 'missing'
    if isinstance(exc, Rejected) and str(exc) == 'changed':
        return 'changed_during_read'
    if isinstance(exc, (fs.Denied, PermissionError, Rejected)):
        return 'denied'
    return 'read_error'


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


def verify_files(items, start=0, limit=VERIFY_PAGE):
    """Authorize each occurrence. Share byte evidence only within this request."""
    require(len(items) <= MAX_INPUTS and 0 <= start <= len(items)
            and 1 <= limit <= VERIFY_PAGE, 'selection_limit')
    require(len({i['id'] for i in items}) == len(items), 'duplicate_id')
    rows, evidence = [], {}
    for item in items[start:start + limit]:
        row = {'id': item['id']}
        rows.append(row)
        try:
            path = relative_source(item)
            version = revision(path)
            require(path.is_file(), 'not_file')
            row['size'] = version[2]
            if version[2] != item['expected_size']:
                row['status'] = 'size_mismatch'
                continue
            key = (str(path), version)
            if key not in evidence:
                try:
                    actual = digest(path)
                    require(revision(path) == version, 'changed')
                    evidence[key] = {'sha256': actual}
                except FileNotFoundError:
                    evidence[key] = {'status': 'changed_during_read'}
                except (ValueError, OSError) as exc:
                    evidence[key] = {'status': read_status(exc)}
            row.update(evidence[key])
            if 'sha256' in row:
                row['status'] = 'match' if row['sha256'] == item['expected_sha256'] else 'digest_mismatch'
        except (ValueError, OSError) as exc:
            row['status'] = read_status(exc)
    end = start + len(rows)
    return {'rows': rows, 'next': end if end < len(items) else None, 'manifest': identity(items)}


def walk(root, directory_name, after='', limit=PAGE):
    """Resume in lexical tuple order. Revisit parents, never follow links."""
    base, folder = selection(root, directory_name, discover=True)
    cursor = tuple(after.split('/')) if after else ()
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
            row = {'id': identity([root, str(base), rel]), 'root': root,
                   'path': str(child) if Path(directory_name).is_absolute() else rel}
            try:
                fs.check(child, discover=True)
                component(name)
                info = plain(child)
                if stat.S_ISDIR(info.st_mode):
                    yield from visit(child, depth + 1)
                    continue
                row.update(status='ok', size=info.st_size, modified_ns=info.st_mtime_ns)
            except (OSError, ValueError) as exc:
                if isinstance(exc, fs.Denied) and exc.code in ('hidden', 'protected_path', 'system'):
                    continue
                if isinstance(exc, Rejected) and str(exc) == 'directory_limit':
                    raise
                row['status'] = error(exc)
            if parts > cursor:
                yield row

    rows = list(islice(visit(folder, 0), limit + 1))
    return {'rows': rows[:limit], 'next': (Path(rows[limit - 1]['path']).relative_to(base).as_posix()
                   if Path(directory_name).is_absolute() else rows[limit - 1]['path']) if len(rows) > limit else None}


def duplicates(rows):
    groups = {}
    for row in rows:
        if row.get('status') == 'ok' and row.get('size') and row.get('sha256'):
            groups.setdefault((row['size'], row['sha256']), []).append(row)
    return [{'size': size, 'sha256': sha, 'locations': copies,
             'logical_repeat_bytes': size * (len(copies) - 1), 'reclaimable_bytes': None}
            for (size, sha), copies in groups.items() if len(copies) > 1]
