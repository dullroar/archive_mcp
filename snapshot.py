"""Local catalog projections. No writes to the collection or historical snapshots."""
import os
from collections import defaultdict
from html import escape
from urllib.parse import quote

import catalog
import mcp_fs_policy as fs
from intake import component, identity, require
from placement import key, matches, relative


def project(root, targets, occurrences, moves, decisions, *, scope):
    """Apply chronological evidence to a copy. Verify current paths before linking."""
    fs.locate(root, roots=[root])
    require(scope and len(targets) <= 500000 and len(moves) + len(decisions) <= 100000, 'selection')
    current = {sid: dict(row) for sid, row in targets.items()}
    history = defaultdict(list)
    redirects = {}
    for move in moves:
        sid = move['target_id']
        item = current[sid]
        require(sid not in redirects and item['owner'] == move['owner'] and key(item) == key(move)
                and item['path'] == move['before'], 'stale_placement')
        for part in move['after'].split('/'):
            component(part)
        history[sid].append(move['before'])
        item['path'] = move['after']
        keeper = move.get('keeper_id')
        if keeper is not None:
            require(keeper != sid and keeper not in redirects and sid not in redirects.values()
                    and key(item) == key(current[keeper]) and item['path'] == current[keeper]['path'],
                    'stale_keeper')
            redirects[sid] = keeper

    states, paths = {}, defaultdict(list)
    for sid, item in current.items():
        if sid in redirects:
            continue
        paths[item['path'].casefold()].append(sid)
        try:
            path = relative(root, item['path'])
            if not os.path.lexists(path):
                states[sid] = 'missing'
            else:
                matches(path, item)
                states[sid] = 'verified'
        except (OSError, ValueError):
            states[sid] = 'unverified'
    duplicates = [ids for ids in paths.values() if len(ids) > 1]
    for group in duplicates:
        for sid in group:
            states[sid] = 'duplicate'
    for sid, keeper in redirects.items():
        current[sid]['path'] = current[keeper]['path']
        states[sid] = states[keeper]

    latest, reversals, conflicts = {}, [], set()
    for event in decisions:
        if event['scope'] != scope:
            continue
        sid = event['target_id']
        item = current[sid]
        require(event['owner'] == item['owner'] and key(event) == key(item)
                and event['original'] == targets[sid]['path'] and event['path'] == item['path'],
                'stale_decision')
        action = event['decision']
        require(action in ('keep', 'exclude', 'restore', 'exclude_image'), 'invalid_decision')
        if action == 'exclude_image':
            survivor = event['survivor_id']
            require(item.get('kind') == 'image' and current[survivor].get('kind') == 'document'
                    and key(item) == key(current[survivor]) and event.get('collection'), 'invalid_exception')
        if sid in latest and latest[sid]['decision'] != action:
            if action == 'restore':
                reversals.append(sid)
                conflicts.discard(sid)
            elif action == 'keep':
                conflicts.add(sid)
        latest[sid] = event

    retired = set()
    for sid, event in latest.items():
        if event['decision'] != 'exclude':
            continue
        if (states[sid] != 'missing' or current[sid].get('protected') or sid in redirects
                or sid in redirects.values() or event.get('confirmation') != 'confirmed'):
            conflicts.add(sid)
        elif sid not in conflicts:
            retired.add(sid)
    held = {sid for sid, state in states.items() if state != 'verified'} - retired
    held.update(conflicts)
    live = current.keys() - retired - held
    views = catalog.views(occurrences, current, live)
    takeout = []
    for row in views['history']:
        sid = row['primary_id']
        action = 'hold' if sid in held else 'exclude' if sid in retired else 'retain'
        event = latest.get(sid, {})
        if event.get('decision') == 'exclude_image' and event['collection'] == row.get('collection'):
            if event['survivor_id'] in live and states[sid] == 'missing' and not current[sid].get('protected'):
                action = 'exclude_image'
            else:
                action = 'hold'
        takeout.append(dict(id=row['id'], target_id=sid, action=action))

    result = dict(scope=scope, targets=current, placements=dict(history), redirects=redirects,
                  **views, states=states, takeout=takeout, duplicate_destinations=duplicates,
                  held=sorted(held), conflicts=sorted(conflicts), retired=sorted(retired),
                  reversals=reversals, restore=[dict(current[sid], target_id=sid) for sid in sorted(retired)],
                  unverified_absences=sorted(sid for sid in held if states[sid] == 'missing'),
                  reverse=[dict(target_id=sid, before=current[sid]['path'], after=history[sid][0])
                           for sid in sorted(live) if history.get(sid) and sid not in redirects
                           and sid not in redirects.values()])
    return dict(result, snapshot=identity(result))


def pages(snapshot, groups):
    """Render root-relative private HTML. Retain variants and record unresolved source IDs."""
    require(snapshot['snapshot'] == identity({k: v for k, v in snapshot.items() if k != 'snapshot'}),
            'snapshot_changed')
    refs = {row['id']: row for row in snapshot['live']}
    unresolved, pages = [], {}
    for group in groups:
        gid = group['id']
        require(gid not in pages and group['kind'] in ('event', 'document'), 'invalid_group')
        lines = []
        for source in group['sources']:
            require(source['certainty'] in ('confirmed', 'uncertain', 'disputed')
                    and source['precision'] in ('instant', 'day', 'month', 'year', 'unknown')
                    and all(source[k] for k in ('owner', 'relationship', 'evidence', 'original_name')),
                    'missing_evidence')
            evidence = ' · '.join(escape(str(source[k])) for k in (
                'id', 'owner', 'original_name', 'relationship', 'evidence', 'certainty', 'precision'))
            links = []
            for sid in [source['id'], *source.get('related_ids', [])]:
                if sid not in refs:
                    unresolved.append(dict(group=gid, source=sid))
                    continue
                path = refs[sid]['path']
                for part in path.split('/'):
                    component(part)
                links.append(f'<a href="{quote(path)}">{escape(str(sid))}</a>')
            if source['id'] in refs:
                lines.append(f'<li>{evidence} {" ".join(links)}</li>')
        if lines:
            title = escape(group['title'])
            pages[gid] = ('<!doctype html><meta charset="utf-8"><title>' + title +
                          '</title><h1>' + title + '</h1><ul>' + ''.join(lines) + '</ul>')
    return dict(pages=pages, unresolved=unresolved, snapshot=snapshot['snapshot'])
