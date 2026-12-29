"""MCP-41. Approved local directory renames and private index reconciliation."""
import json
import os
import sqlite3
import stat
import unicodedata
from contextlib import closing, nullcontext
from pathlib import Path

import catalog
import mcp_fs_policy as fs
from intake import component, digest, identity, plain, require
from placement import _sync, key


def _scope():
    # Share the mount snapshot and Windows attribute bridge for the whole scan.
    return fs.scope() if fs._request.get() is None else nullcontext()


def _fold(name):
    return unicodedata.normalize('NFC', name.casefold())


def _name(value):
    return '/'.join(component(part) for part in value.split('/'))


def _under(name, prefix):
    return name == prefix or name.startswith(prefix + '/')


def _readonly(path, info):
    attrs = getattr(info, 'st_file_attributes', None)
    if attrs is None:
        ctx = fs._request.get()
        native = fs._local(path, ctx)
        if native:  # WSL mode bits do not describe the Windows read-only flag.
            attrs = fs._windows(ctx, native)[-1][0]
    if attrs is not None:
        return bool(attrs & stat.FILE_ATTRIBUTE_READONLY)
    return not info.st_mode & 0o222


def _directory(path):
    fs.check(path, output=True, discover=True)
    info = plain(path)
    require(stat.S_ISDIR(info.st_mode) and info.st_ino, 'invalid_directory')
    return [info.st_dev, info.st_ino, _readonly(path, info)]


def _present(path):
    names = [name for name in os.listdir(path.parent) if _fold(name) == _fold(path.name)]
    require(not names or names == [path.name], 'collision')
    return bool(names)


def _positions(root, changes, done, pending):
    require(changes and 0 <= done <= len(changes), 'selection')
    names = sorted(_fold(_name(name)) for pair in changes.items() for name in pair)
    seen = set()
    for name in names:
        parts = name.split('/')
        require(not any('/'.join(parts[:i]) in seen for i in range(1, len(parts) + 1)), 'collision')
        seen.add(name)

    moves, count = [], 0
    for i, (before, after) in enumerate(sorted(changes.items())):
        src, dst = root / before, root / after
        parents = [_directory(p) for p in (src.parent, dst.parent)]
        fs.check(src, output=True, discover=True)
        fs.check(dst, output=True, discover=True)
        old, new = _present(src), _present(dst)
        require(not (old and new), 'collision')
        require(old or new, 'missing_collection')
        require(new == (i < done) or (pending and i == done), 'placement_changed')
        count += int(new)
        directory = _directory(dst if new else src)
        require(directory[0] == parents[0][0] == parents[1][0], 'cross_volume')
        moves.append(dict(before=before, after=after, parents=parents, directory=directory))
    return moves, count


def _pins(index, root, moves):
    pins = index['pins']
    require({index['baseline'], index['ledger']} <= set(pins.values()), 'missing_pin')
    for name, expected in pins.items():
        path = Path(name)
        require(path.is_absolute() and all(not path.is_relative_to(root / move[field])
                for move in moves for field in ('before', 'after')), 'pin_location')
        fs.locate(path, discover=True)
        require(digest(path) == expected, 'pin_changed')


def _reconcile(index, moves):
    """Project the original index once, regardless of how many steps have run."""
    targets, active = index['targets'], set(index['active'])
    placements = index['placements']
    require(len(active) == len(index['active']) and placements.keys() <= active, 'invalid_selection')
    catalog.views(index['occurrences'], targets, active)
    updated, paths, occupied = dict(targets), {}, set()
    for sid in sorted(active):
        target = targets[sid]
        before = _name(target['path'])
        path = _name(placements.get(sid, before))
        after = path
        for move in moves:
            require(not _under(_fold(path), _fold(move['after'])), 'collision')
            if _under(_fold(path), _fold(move['before'])):
                require(sid not in placements and path.startswith(move['before'] + '/'), 'invalid_placement')
                after = move['after'] + path[len(move['before']):]
        require(_fold(after) not in occupied, 'collision')
        occupied.add(_fold(after))
        paths[path] = sid
        if after != before:
            updated[sid] = dict(target, path=after, history=[*target.get('history', []), before])

    rows = []
    for row in index['occurrences']:
        sid = row['primary_id']
        if sid in active:
            prior, target = targets[sid], updated[sid]
            require(row['path'] in (prior['path'], placements.get(sid, prior['path']))
                    or row['path'] in prior.get('history', []), 'stale_path')
            if row['path'] != target['path']:
                row = dict(row, path=target['path'], history=[*row.get('history', []), row['path']])
        rows.append(row)
    return dict(index, targets=updated, occurrences=rows), paths


def _inventory(root, moves, count, index, paths, verification):
    # Use pre-move names in the digest. A rename changes the directory ctime.
    records, readonly = [], set()
    remaining = paths.copy()

    def file(path, name):
        require(name in remaining, 'unindexed_file')
        sid = remaining.pop(name)
        size, sha = key(index['targets'][sid])
        info = plain(path)
        require(stat.S_ISREG(info.st_mode) and info.st_size == size, 'changed')
        if verification == 'sha256':
            require(digest(path) == sha, 'changed')
        records.append([name, sid, info.st_dev, info.st_ino, size, info.st_mtime_ns])

    def tree(before, after, volume, renamed):
        path = root / (after if renamed else before)
        dev, ino, ro = _directory(path)
        require(dev == volume, 'cross_volume')
        if ro:
            readonly.add(before)
        records.append([before, None, dev, ino, ro])
        seen = set()
        for child in sorted(path.iterdir()):
            name = component(child.name)
            require(_fold(name) not in seen, 'collision')
            seen.add(_fold(name))
            old, new = before + '/' + name, after + '/' + name
            fs.check(child, output=True, discover=True)
            fs.check(root / (old if renamed else new), output=True, discover=True)
            info = plain(child)
            require(info.st_dev == volume, 'cross_volume')
            if stat.S_ISDIR(info.st_mode):
                tree(old, new, volume, renamed)
            else:
                file(child, old)

    for i, move in enumerate(moves):
        before, after = move['before'], move['after']
        for name, parent in zip((before, after), move['parents'], strict=True):
            if parent[2]:
                readonly.add((root / name).parent.relative_to(root).as_posix())
        tree(before, after, move['directory'][0], i < count)
    moved = len(paths) - len(remaining)
    for name in sorted(remaining):
        require(not any(_under(name, m['before']) for m in moves), 'missing_target')
        fs.check(root / name, discover=True)
        file(root / name, name)
    return dict(inventory_sha256=identity(records), moved_files=moved, active_files=len(paths),
                hashed_files=len(paths) if verification == 'sha256' else 0,
                read_only_directories=sorted(readonly))


def _snapshot(root, changes, index, verification, done=0, pending=False):
    require(verification in ('metadata', 'sha256') and root.is_absolute(), 'invalid_request')
    fs.locate(root, roots=[root], output=True)
    moves, count = _positions(root, changes, done, pending)
    updated, paths = _reconcile(index, moves)
    evidence = _inventory(root, moves, count, index, paths, verification)
    _pins(index, root, moves)
    body = dict(version=1, root=str(root), moves=moves, index_sha256=identity(index),
                result_sha256=identity(updated), placements=index['placements'].copy(),
                verification=verification, sync_status='unknown', **evidence)
    return dict(body, token=identity(body)), count, updated


def preview(root, changes, index, *, verification='metadata'):
    """Bind each original directory, absent destination and complete private index."""
    with _scope():
        return _snapshot(root, changes, index, verification)[0]


def _rename(src, dst):
    if os.name == 'nt':
        os.rename(src, dst)  # Windows fails if the destination exists.
    else:
        fs.publish(src, dst)  # Linux directory links fail and select RENAME_NOREPLACE.


def _verify(root, plan, index, done, pending=False):
    changes = {m['before']: m['after'] for m in plan['moves']}
    current, count, updated = _snapshot(root, changes, index, plan['verification'], done, pending)
    require(current == plan, 'plan_changed')
    return count, updated


def apply(root, plan, approved_token, journal, index):
    """Retry with the original index. Only a durable intent permits a missing source."""
    require(plan['token'] == approved_token == identity({k: v for k, v in plan.items() if k != 'token'})
            and str(root) == plan['root'] and identity(index) == plan['index_sha256'], 'plan_changed')
    with _scope():
        require(journal.is_absolute() and not journal.is_relative_to(root), 'journal_location')
        fs.locate(journal, output=True)
        require(journal.parent.is_dir() and (not journal.exists() or plain(journal).st_nlink == 1)
                and journal not in map(Path, index['pins']), 'journal_location')
        with closing(sqlite3.connect(journal, timeout=2, isolation_level=None)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS collections '
                       '(token TEXT PRIMARY KEY, plan TEXT, done INTEGER, pending INTEGER)')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT plan,done,pending FROM collections WHERE token=?',
                             (approved_token,)).fetchone()
            if row:
                require(json.loads(row[0]) == plan, 'journal_mismatch')
            done, pending = row[1:] if row else (0, False)
            count, updated = _verify(root, plan, index, done, pending)
            db.execute('INSERT OR IGNORE INTO collections VALUES(?,?,0,0)', (approved_token, json.dumps(plan)))
            for i, move in enumerate(plan['moves']):
                if i < done:
                    continue
                src, dst = root / move['before'], root / move['after']
                if i >= count:
                    db.execute('UPDATE collections SET pending=1 WHERE token=?', (approved_token,))
                    db.commit()
                    db.execute('BEGIN IMMEDIATE')
                    require([_directory(p) for p in (src.parent, dst.parent)] == move['parents']
                            and _directory(src) == move['directory'], 'placement_changed')
                    require(not _present(dst), 'collision')
                    _rename(src, dst)
                _sync(dst.parent)
                if src.parent != dst.parent:
                    _sync(src.parent)
                require(not _present(src) and _directory(dst) == move['directory'], 'placement_changed')
                db.execute('UPDATE collections SET done=?, pending=0 WHERE token=?', (i + 1, approved_token))
                db.commit()
                db.execute('BEGIN IMMEDIATE')
            if done != len(plan['moves']):
                _, updated = _verify(root, plan, index, len(plan['moves']))
            db.commit()
    views = catalog.views(updated['occurrences'], updated['targets'], updated['active'])
    return dict(index=updated, live=views['live'], verification=plan['verification'],
                hashed_files=plan['hashed_files'], sync_status='unknown')


def reverse_preview(root, plan, index):
    """Check the finished placement against the original index before proposing undo."""
    with _scope():
        _, updated = _verify(root, plan, index, len(plan['moves']))
        changes = {m['after']: m['before'] for m in plan['moves']}
        return preview(root, changes, updated, verification=plan['verification'])
