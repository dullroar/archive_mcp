"""MCP-31. Local, owner-approved placement only. No MCP registration or retirement."""
import csv
import json
import os
import re
import sqlite3
from contextlib import closing

import catalog
import mcp_fs_policy as fs
from intake import component, digest, identity, locate, require


def key(row):
    size = row.get('bytes', row.get('size'))
    sha = row['sha256'].lower()
    require(re.fullmatch('[0-9]{1,20}', str(size)) and re.fullmatch('[0-9a-f]{64}', sha), 'bad_identity')
    return int(size), sha


def relative(root, value):
    parts = [component(p) for p in value.split('/')]
    if len(parts) > 1:
        locate(root, '/'.join(parts[:-1]))
    candidate = root.joinpath(*parts)
    fs.check(candidate, output=True)
    require(candidate.parent.is_dir() and candidate.parent.resolve() == candidate.parent, 'unsafe_parent')
    return candidate


def matches(path, row):
    n, sha = key(row)
    require(path.is_file() and path.stat().st_size == n and digest(path) == sha, 'changed')


def positions(root, moves):
    seen = set()
    for row in moves:
        for field in ('before', 'after'):
            path = relative(root, row[field])
            name = str(path).casefold()
            require(name not in seen, 'collision')
            seen.add(name)
        yield root / row['before'], root / row['after']


def preview(root, baseline, targets, changes):
    """Changes map stable target IDs to relative paths in existing directories."""
    fs.locate(root, roots=[root], output=True)
    require(re.fullmatch('[0-9a-f]{64}', baseline) and 0 < len(changes) <= 10000, 'selection')
    moves = []
    for target, after in sorted(changes.items()):
        row = targets[target]
        n, sha = key(row)
        moves.append(dict(target_id=target, before=row['path'], after=after, bytes=n, sha256=sha))
    for row, (src, dst) in zip(moves, positions(root, moves), strict=True):
        require(not os.path.lexists(dst), 'collision')
        matches(src, row)
        require(src.stat().st_dev == dst.parent.stat().st_dev, 'cross_volume')
    body = dict(version=1, root=str(root), baseline=baseline, moves=moves)
    return dict(**body, token=identity(body))


def _sync(folder):
    if os.name == 'posix':
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def apply(root, plan, approved_token, journal, targets, occurrences):
    """Persist intent first. Resume from verified filesystem state, never from names alone."""
    body = {k: plan[k] for k in ('version', 'root', 'baseline', 'moves')}
    require(approved_token == identity(body) == plan['token'] and str(root) == body['root'], 'plan_changed')
    fs.locate(root, roots=[root], output=True)
    fs.locate(journal, output=True)
    require(not journal.is_relative_to(root) and journal.parent.is_dir(), 'journal_location')
    rows = body['moves']
    require(0 < len(rows) <= 10000 and len({r['target_id'] for r in rows}) == len(rows), 'selection')
    updated = {i: dict(row) for i, row in targets.items()}
    paths = list(positions(root, rows))
    with closing(sqlite3.connect(journal, timeout=2, isolation_level=None)) as con:
        con.execute('PRAGMA synchronous=FULL')
        con.execute('CREATE TABLE IF NOT EXISTS plans(token TEXT PRIMARY KEY, body TEXT, complete INTEGER)')
        con.execute('CREATE TABLE IF NOT EXISTS steps(token TEXT, seq INTEGER, done INTEGER, PRIMARY KEY(token,seq))')
        con.execute('BEGIN IMMEDIATE')
        entry = con.execute('SELECT body,complete FROM plans WHERE token=?', (approved_token,)).fetchone()
        if entry:
            require(json.loads(entry[0]) == body, 'journal_mismatch')
        for row, (src, dst) in zip(rows, paths, strict=True):
            target = updated[row['target_id']]
            require(key(target) == key(row) and target['path'] in (row['before'], row['after']), 'target_changed')
            target['path'] = row['after']
            if not entry:
                matches(src, row)
                require(not os.path.lexists(dst), 'collision')
            if os.path.lexists(dst):
                matches(dst, row)
                require(not src.exists() or src.samefile(dst), 'collision')
            else:
                matches(src, row)
                require(src.stat().st_dev == dst.parent.stat().st_dev, 'cross_volume')
        for row in occurrences:
            require(row['primary_id'] in updated and row['sha256'] == updated[row['primary_id']]['sha256'],
                    'stale_reference')
        con.execute('INSERT OR IGNORE INTO plans VALUES(?,?,0)', (approved_token, json.dumps(body)))
        con.commit()
        for i, (row, (src, dst)) in enumerate(zip(rows, paths, strict=True)):
            con.execute('BEGIN IMMEDIATE')
            step = con.execute('SELECT done FROM steps WHERE token=? AND seq=?', (approved_token, i)).fetchone()
            if not step:
                require(not os.path.lexists(dst), 'collision')
                matches(src, row)
                con.execute('INSERT INTO steps VALUES(?,?,0)', (approved_token, i))
                con.commit()
                con.execute('BEGIN IMMEDIATE')
            if not os.path.lexists(dst):
                require(not step or not step[0], 'placement_changed')
                matches(src, row)
                fs.publish(src, dst)
                _sync(dst.parent)
            matches(dst, row)
            if os.path.lexists(src):
                require((not step or not step[0]) and src.samefile(dst), 'collision')
                matches(src, row)
                src.unlink()
                _sync(src.parent)
            con.execute('UPDATE steps SET done=1 WHERE token=? AND seq=?', (approved_token, i))
            con.commit()
        linked = catalog.relink(root, occurrences, updated)
        con.execute('UPDATE plans SET complete=1 WHERE token=?', (approved_token,))
    return dict(baseline=body['baseline'], targets=updated, occurrences=linked)


def reverse_preview(root, plan, targets):
    return preview(root, plan['baseline'], targets, {r['target_id']: r['before'] for r in plan['moves']})


def takeout(baseline_csv, expected, ledger, *, placements=(), scope='Google Photos intake'):
    """Read the TakeoutReview CSV and append-only JSONL without importing its executable."""
    for path in (baseline_csv, ledger):
        fs.locate(path)
    require(digest(baseline_csv) == expected, 'baseline_changed')
    targets, groups, decisions, exceptions = {}, {}, {}, {}
    with baseline_csv.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            sid, k = row['target_id'], key(row)
            require(sid and sid not in targets, 'duplicate_baseline')
            targets[sid] = dict(path=row['path'], bytes=k[0], sha256=k[1])
            groups.setdefault(k, []).append((sid, row.get('kind')))
    pairs = {}
    for group in groups.values():
        if len(group) > 1:
            by_kind = {kind: sid for sid, kind in group}
            require(len(group) == 2 and set(by_kind) == {'image', 'document'}, 'duplicate_baseline')
            pairs[by_kind['image']] = by_kind['document']
    require(digest(baseline_csv) == expected, 'baseline_changed')
    for move in placements:
        target = targets[move['target_id']]
        require(key(move) == key(target), 'placement_changed')
        target['path'] = move['after']
    snapshot = digest(ledger)
    with ledger.open(encoding='utf-8-sig') as stream:
        for line in stream:
            event = json.loads(line)
            sid = event['target_id']
            require(sid in targets and event['baseline'] == expected and key(event) == key(targets[sid]),
                    'invalid_ledger')
            action = event['decision']
            if action in ('exclude_image', 'restore_image'):
                collection = event.get('collection')
                require(sid in pairs and event.get('survivor_id') == pairs[sid]
                        and event.get('kind') == 'image' and isinstance(collection, str)
                        and collection.strip() and isinstance(event.get('scope'), str)
                        and event['scope'].strip(), 'invalid_exception')
                if event['scope'] == scope:
                    exceptions.setdefault(sid, {})[collection] = action
            else:
                require(action in ('restore', 'exclude'), 'invalid_ledger')
                if event['scope'] == scope:
                    decisions[sid] = action
                    if action == 'restore':
                        exceptions.pop(sid, None)
    require(snapshot == digest(ledger), 'ledger_changed')
    return dict(baseline=expected, ledger=snapshot, targets=targets, decisions=decisions,
                pairs=pairs, exceptions=exceptions, scope=scope)


def _survivor_verified(root, targets, photo, survivor):
    """Check both names now. Never repoint the retired target at the existing path."""
    if root is None:
        return False
    try:
        old, kept = targets[photo], targets[survivor]
        require(key(old) == key(kept), 'changed')
        for row in (old, kept):
            fs.locate(row['path'], roots=[root], discover=True)
        matches(locate(root, kept['path']), kept)
        try:
            locate(root, old['path'])
        except FileNotFoundError:
            return True
    except (ValueError, OSError):
        pass
    return False


def reconcile(review, occurrences, *, live, complete=False, bin_keys=(), root=None):
    """Join verified inventory evidence to host occurrence IDs, preserving every membership.

    live maps target IDs to outcomes from the owner's full-scope scan. An incomplete
    scan cannot authorize suppression. Bin evidence is corroboration only.
    """
    pairs = review.get('pairs', {})
    survivors = set(pairs.values())
    by_key = {}
    for sid, target in review['targets'].items():
        if sid not in survivors:
            k = key(target)
            require(k not in by_key, 'duplicate_baseline')
            by_key[k] = sid
    verified = {}
    rows, seen, evidence = [], set(), []
    counts = dict(skipped=0, retained=0, unresolved=0, failed=0)
    for item in occurrences:
        occurrence = item['id']
        require(occurrence not in seen, 'duplicate_occurrence')
        seen.add(occurrence)
        sid, action, corroborated = None, 'retained', False
        evidence.append([occurrence, item.get('size', item.get('bytes')), item.get('sha256'),
                         item.get('kind'), item.get('collection'), item.get('status')])
        try:
            k = key(item)
            sid = by_key.get(k)
            if item.get('status', 'ok') != 'ok':
                action = 'failed'
            elif sid in pairs:
                survivor = pairs[sid]
                choices = review['exceptions'].get(sid, {})
                collection = item.get('collection')
                if item['kind'] == 'image' and 'exclude_image' in choices.values():
                    if not isinstance(collection, str) or not collection.strip():
                        action = 'unresolved'
                    elif choices.get(collection) == 'exclude_image':
                        action = 'unresolved'
                        if (complete is True and live.get(sid) == 'found_elsewhere'
                                and live.get(survivor) == 'verified'):
                            if sid not in verified:
                                verified[sid] = _survivor_verified(root, review['targets'], sid, survivor)
                            if verified[sid]:
                                action = 'skipped'
            elif sid and item['kind'] in ('image', 'video') and review['decisions'].get(sid) == 'exclude':
                corroborated = k in bin_keys
                status = live.get(sid)
                if status == 'missing' and complete:
                    action = 'skipped'
                elif status not in ('verified', 'found_elsewhere', 'restored'):
                    action = 'unresolved'
        except (ValueError, KeyError, TypeError, AttributeError):
            action = 'failed'
        counts[action] += 1
        row = dict(id=occurrence, target_id=sid, action=action, bin_match=corroborated)
        if sid in pairs:
            row['survivor_id'] = pairs[sid]
        rows.append(row)
    return dict(rows=rows, totals=counts, manifest=identity([review['baseline'], review['ledger'], review.get('scope'),
                                                        evidence, rows]))
