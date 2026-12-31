"""Trusted host only. Review photo evidence without changing files or decisions."""
from collections import defaultdict
from copy import deepcopy
from pathlib import PurePosixPath
import re

import archives
import extraction
import intake
from intake import identity, require
from placement import key


def inventory(items):
    """Hash every member and resolve sidecars across all parts before grouping."""
    require(0 < len(items) <= extraction.MAX_PARTS and len({i['id'] for i in items}) == len(items), 'selection')
    budget = dict(entries=archives.MAX_ENTRIES, bytes=archives.MAX_EXPANDED)
    rows, containers = [], []
    for item in items:
        result = archives.visit(item, 'photos', budget=budget)
        require(all(r['status'] == 'ok' for r in result['rows']), 'incomplete_inventory')
        containers.append(dict(item, sha256=result['sha256']))
        rows.extend(r for r in result['rows'] if not r['directory'])
    require(rows and all(r['status'] == 'ok' and 'sha256' in r for r in rows), 'incomplete_inventory')
    archives.associations(rows)
    by_id = {r['id']: r for r in rows}
    for side in rows:
        for sid in side.get('candidates', []):
            target = by_id[sid]
            target.setdefault('sidecars', []).append(side['id'])
            if side.get('review'):
                target['ambiguous_sidecar'] = True
            if side.get('favorite'):
                target['favorite'] = True
    return dict(rows=rows, containers=containers, token=identity([containers, rows]))


def _variant(row, name):
    signals = set(row.get('signals', []))
    if row.get('format') == 'GIF' or re.search(r'animat|\.gif$', name):
        return 'animation'
    if (row.get('format') in ('MOV', 'MP4') or 'motion' in signals or 'motion' in name
            or name.endswith(('.mov', '.mp4'))):
        return 'motion'
    if 'collage' in name or 'collage' in signals:
        return 'collage'
    if 'edit' in name or 'edit' in signals:
        return 'edit'
    if 'effect' in signals or re.search(r'portrait|long[ _.-]?exposure|original|action[ _.-]?pan', name):
        return 'effect'
    if signals or row.get('format') not in ('HEIC', 'HEIF', 'JPEG') or not row.get('group_id'):
        return 'ambiguous'
    return 'frame'


def bursts(records, members, prior=()):
    """Join complete metadata pages by occurrence ID. Preserve prior approved picks as evidence."""
    by_id = {r['id']: r for r in members}
    require(len(by_id) == len(members) and len({r['source_id'] for r in records}) == len(records),
            'duplicate_occurrence')
    groups, decisions = defaultdict(list), defaultdict(list)
    starred = {key(m) for m in members if m.get('favorite')}
    covered = {r['source_id'] for r in records}
    missing = [m['id'] for m in members if m['id'] not in covered
               and PurePosixPath(m['name']).suffix.lower() in ('.jpg', '.jpeg', '.heic', '.heif', '.gif')]
    for decision in prior:
        decisions[decision['group_id']].append(decision)
    for row in records:
        member = by_id[row['source_id']]
        require(row.get('sha256') and key(row) == key(member), 'stale_frame')
        name = PurePosixPath(member['name']).name.lower()
        kind = _variant(row, name)
        issues = set(row['reasons'])
        if row['status'] != 'ok':
            issues.add('incomplete_frame')
        if member.get('ambiguous_sidecar'):
            issues.add('ambiguous_sidecar')
        if member.get('protected'):
            issues.add('protected')
        frame = dict(id=member['id'], sha256=row['sha256'], bytes=row['bytes'], kind=kind, format=row['format'],
                     album=member['album'], sidecars=member.get('sidecars', []), issues=sorted(issues),
                     linked=len(row.get('group_fields', {})) >= 2,
                     numbered=bool(re.search(r'burst[ _.-]*[0-9]+', name)),
                     cover='cover' in name, primary=True in row['primary'].values(),
                     picks=row['picks'], sequence=row['sequence'], origins=row['selection_origins'],
                     favorite=bool(key(member) in starred or True in row['favorites'].values()))
        groups[row['group_id'] or 'unknown-' + frame['id']].append(frame)
    reports = []
    for gid, frames in groups.items():
        problems = {reason for r in frames for reason in r['issues']}
        actual = [r for r in frames if r['kind'] == 'frame']
        if len(actual) != len(frames):
            problems.add('protected_variant')
        distinct = {key(r) for r in actual}
        if missing:
            problems.add('incomplete_manifest')
        sequence = {key(r) for r in actual if r['sequence'] or r['numbered']}
        # Two Apple or Google variants can share an identifier. Require sequence
        # evidence, linked camera fields across a longer run, or explicit picks.
        linked = len(distinct) >= 3 and all(r['linked'] for r in actual)
        if len(distinct) < 2 or (sequence != distinct and not linked and not any(r['picks'] for r in actual)):
            problems.add('ambiguous_sequence')
        numbers = defaultdict(set)
        for frame in actual:
            for n in frame['sequence'].values():
                numbers[n].add(key(frame))
        if (any(len(values) != 1 for values in numbers.values())
                or len(numbers) > len({k for values in numbers.values() for k in values})):
            problems.add('conflicting_sequence')
        primary = {key(r) for r in actual if r['primary']}
        explicit = {key(r) for r in actual if True in r['picks'].values()}
        favorites = {key(r) for r in frames if r['favorite']}
        previous = {key(r) for r in decisions[gid]}
        if previous - distinct:
            problems.add('missing_keeper')
        if len(primary) > 1:
            problems.add('conflicting_primary')
        if any(r['cover'] and not r['primary'] for r in actual):
            problems.add('unconfirmed_cover')
        chosen = primary | explicit | previous
        if not chosen:
            problems.add('missing_selection')
        if len(chosen) > 1 or any(key(r) in chosen and False in r['picks'].values() for r in actual):
            problems.add('conflicting_selection')
        if favorites - chosen:
            problems.add('other_favorite')
        keeper = None
        if not problems:
            size, sha = next(iter(chosen))
            keeper = dict(bytes=size, sha256=sha, occurrences=[r['id'] for r in actual if key(r) in chosen])
        reports.append(dict(group_id=gid, frames=frames, prior=decisions[gid], keeper=keeper,
                            reasons=sorted(problems) or ['prior' if previous else 'explicit' if explicit else 'primary']))
    for gid in sorted(decisions.keys() - groups.keys()):
        reports.append(dict(group_id=gid, frames=[], keeper=None, prior=decisions[gid], reasons=['missing_keeper']))
    return reports


def burst_proof(report, occurrence, approved_snapshot):
    """Construct a receipt only for an explicitly approved, unchanged group."""
    require(report['keeper'] and approved_snapshot == identity(report), 'unapproved_burst')
    frames = {f['id']: f for f in report['frames']}
    source = frames[occurrence]
    keeper = frames[report['keeper']['occurrences'][0]]
    require(source['kind'] == keeper['kind'] == 'frame' and not source['favorite']
            and key(source) != key(keeper) == key(report['keeper']), 'invalid_selection')
    gid = report['group_id']
    return dict(kind='burst', receipt_id=approved_snapshot, group_id=gid, approved=True, distinct_frames=True,
                source=dict(source, group_id=gid), keeper=dict(keeper, group_id=gid))


def decision(source, owner, scope, relation, *, approval, keeper=None, proof=None, previous=None,
             retired=None):
    """Bind an owner record to exact bytes. The caller retains this immutable event privately."""
    require(owner and scope and approval and source['id'] and source['outer_sha256'], 'approval')
    require(relation in ('equal', 'conversion', 'burst', 'restore', 'pin'), 'relationship')
    occurrence = {k: source[k] for k in ('id', 'source_id', 'outer_sha256', 'index', 'name', 'album')}
    occurrence.update(bytes=key(source)[0], sha256=key(source)[1], sidecars=source.get('sidecars', []))
    if relation in ('conversion', 'burst'):
        require(not any(source.get(k) for k in ('favorite', 'protected', 'ambiguous_sidecar')), 'protected')
    if relation in ('restore', 'pin'):
        require(keeper is None and previous, 'reversal')
    else:
        require(keeper and keeper['owner'] == owner and keeper['id'], 'keeper')
        same = key(source) == key(keeper)
        require(same == (relation == 'equal'), 'relationship')
        if not same:
            require(proof and proof.get('receipt_id') and proof.get('kind') == relation
                    and key(proof['source']) == key(source) and key(proof['keeper']) == key(keeper),
                    'unverified_pair')
            if relation == 'conversion':
                require(proof.get('verified') is True and proof.get('metadata_checked') is True
                        and proof.get('source_format') and proof.get('keeper_format')
                        and proof['source_format'] != proof['keeper_format'], 'unverified_conversion')
            else:
                require(proof.get('group_id') and proof['source'].get('id') == source['id']
                        and proof['source'].get('group_id') == proof['group_id']
                        and proof['keeper'].get('group_id') == proof['group_id']
                        and proof.get('approved') is True
                        and proof.get('distinct_frames') is True, 'unapproved_burst')
    if retired is not None:
        require(key(retired) == key(source) and retired.get('path') and retired.get('receipt_id'),
                'retirement_evidence')
    event = dict(source=occurrence, owner=owner, scope=scope, relation=relation, approval=approval,
                 keeper=keeper, proof=proof, previous=previous, retired=retired)
    return deepcopy(dict(event, decision_id=identity(event)))


def _history(events, owner, scope):
    latest, history = {}, {}
    for event in events:
        uid = event['decision_id']
        require(uid == identity({k: v for k, v in event.items() if k != 'decision_id'}), 'changed_history')
        if uid in history or (event['owner'], event['scope']) != (owner, scope):
            continue
        checked = decision(**{k: v for k, v in event.items() if k != 'decision_id'})
        k = key(checked['source'])
        require(checked == event and event['previous'] == latest.get(k, {}).get('decision_id'),
                'conflicting_history')
        latest[k] = event
        history[uid] = event
    return latest, list(history.values())


def _resolve(keeper, moves):
    """Replay only ordered moves for this target. Check abandoned names for restorations."""
    current = dict(keeper)
    visited = set()
    for move in moves:
        require(move['owner'] == keeper['owner'] and key(move) == key(keeper)
                and move['before'] == current['path'] and move['root'] == current['root'], 'stale_move')
        visited.add((current['root'], current['path']))
        current.update(root=move.get('after_root', move['root']), path=move['after'])
        require((current['root'], current['path']) not in visited, 'move_cycle')
    for root, name in sorted(visited):
        _absent(dict(root=root, path=name))
    path = intake.relative_source(current)
    require(path.stat().st_size == key(current)[0] and intake.digest(path) == key(current)[1], 'changed_keeper')
    return current, intake.revision(path)[:2]


def _absent(record):
    # Only a missing leaf in an available, authorized directory counts as absent.
    path = PurePosixPath(record['path'])
    require(not path.is_absolute() and '..' not in path.parts, 'unsafe_path')
    intake.component(path.name)
    _, parent = intake.selection(record['root'], str(path.parent))
    require(parent.is_dir(), 'unavailable_parent')
    try:
        intake.relative_source(record)
    except FileNotFoundError:
        return
    raise intake.Rejected('restored_or_changed')


def review_zip(items, token, owner, scope, events, *, moves=(), protected=(), favorites=(), expected=None):
    """Rebuild an exact membership snapshot and recheck all keepers. No retirement action."""
    require(owner and scope and len(events) + len(moves) <= 100000, 'selection')
    manifest = inventory(items)
    require(token == manifest['token'], 'changed_inventory')
    latest, history = _history(events, owner, scope)
    blocked = {key(r) for r in protected}
    stars = {key(r) for r in favorites}
    stars.update(key(r) for r in manifest['rows'] if r.get('favorite'))
    chains = defaultdict(list)
    for move in moves:
        chains[move['target_id']].append(move)
    containers = {intake.revision(intake.source(i))[:2] for i in items}
    resolved, links, reasons = {}, [], set()
    paths = {}
    for row in manifest['rows']:
        k = key(row)
        event = latest.get(k)
        issues = set()
        target = None
        relation = event['relation'] if event else None
        if not event or relation in ('restore', 'pin'):
            issues.add(relation or 'no_decision')
        if k in blocked:
            issues.add('protected')
        if relation == 'burst' and _variant(event['proof']['source'],
                                           PurePosixPath(row['name']).name.lower()) != 'frame':
            issues.add('protected_variant')
        if k in stars and relation != 'equal':
            issues.add('favorite')
        if row.get('ambiguous_sidecar') or row.get('review'):
            issues.add('ambiguous_sidecar')
        if event and event['keeper']:
            keeper = event['keeper']
            try:
                if event['retired']:
                    _absent(event['retired'])
                sid = keeper['id']
                if sid not in resolved:
                    current, stamp = _resolve(keeper, chains[sid])
                    require(stamp not in containers, 'container_is_keeper')
                    require(stamp not in paths, 'duplicate_keeper')
                    paths[stamp] = sid
                    resolved[sid] = (keeper, current)
                require(resolved[sid][0] == keeper, 'conflicting_keeper')
                target = resolved[sid][1]
                if key(target) in latest and latest[key(target)]['relation'] in ('conversion', 'burst'):
                    issues.add('superseded_keeper')
            except (OSError, ValueError) as exc:
                issues.add(intake.error(exc))
        reasons.update(issues)
        links.append(dict(occurrence=row['id'], part=row['source_id'], index=row['index'], name=row['name'],
                          bytes=k[0], sha256=k[1], album=row['album'], sidecars=row.get('sidecars', []),
                          decision_id=event['decision_id'] if event else None, relation=relation,
                          keeper=target, reasons=sorted(issues)))
    totals = dict(occurrences=len(links), source_bytes=sum(r['bytes'] for r in links),
                  keeper_bytes=sum(key(target)[0] for _, target in resolved.values()),
                  linked_bytes=sum(r['bytes'] for r in links if not r['reasons']))
    body = dict(containers=manifest['containers'], inventory=token, owner=owner, scope=scope, history=history, moves=list(moves), links=links,
                totals=totals, reasons=sorted(reasons))
    snapshot = identity(body)
    return dict(body, snapshot=snapshot, eligible=not reasons and expected == snapshot)


async def compare_page(host, pairs, offset=0, limit=2):
    """Use identical ordered requests. Never join stale evidence from the two servers."""
    require(0 < limit <= 2 and 0 <= offset < len(pairs) <= 512, 'selection')
    args = dict(pairs=pairs, offset=offset, limit=limit)
    metadata = await host.call('metadata', 'compare_photo_metadata', **args)
    pixels = await host.call('vips', 'compare_renderings', **args)
    results = []
    end = min(len(pairs), offset + limit)
    next_offset = end if end < len(pairs) else None
    for page in (metadata, pixels):
        require(page['next_offset'] == next_offset and page['total'] == len(pairs)
                and len(page['results']) == end - offset, 'incomplete_page')
    for pair, tags, view in zip(pairs[offset:end], metadata['results'], pixels['results']):
        uid = identity([pair['left']['source_id'], pair['right']['source_id']])
        require(uid == tags['pair_id'] == view['pair_id'], 'changed_pair')
        issues = set(tags['reasons'] + view['reasons'])
        for side in ('left', 'right'):
            a, b = tags[side], view[side]
            require(a['source_id'] == b['source_id'] == pair[side]['source_id'], 'changed_pair')
            if not a.get('sha256') or not b.get('sha256'):
                issues.add('incomplete_pair')
            elif key(a) != key(b):
                issues.add('changed_pair')
        joined = not issues.intersection({'incomplete_pair', 'changed_pair'}) and view['status'] == 'ok'
        results.append(dict(pair_id=uid, metadata=tags, pixels=view, joined=joined,
                            original='unknown', removal_authorized=False, reasons=sorted(issues)))
    return dict(next_offset=next_offset, results=results, heic_decoder=pixels.get('heic_decoder'))
