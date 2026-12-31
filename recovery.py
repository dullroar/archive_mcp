"""Local host only. Pin a many-to-one ZIP recovery map before retiring its container."""
from collections import Counter
import hashlib
import json
import os
import shutil

import conversion
import extraction
import intake
from intake import require
import mcp_fs_policy as fs
import placement
import retirement

MAX_PATHS = 500000


def _destination(alias):
    # Keep the original spelling in the map. No review tree can activate Git metadata.
    parts = [alias['project'], *alias['path'].split('/')]
    return '/'.join('archived-git-data' if intake.component(part).casefold() == '.git'
                    else part for part in parts)


def _keepers(root, keepers):
    fs.locate(root, roots=[root])
    for target in keepers.values():
        path = placement.relative(root, target['path'])
        placement.matches(path, target)
        require(list(intake.revision(path)) == target['version'], 'stale_keeper')


def preview(root, item, owner, extraction_token, aliases, keepers):
    """Reconcile a complete original path map against the current ZIP and explicit live files."""
    require(owner and 0 < len(aliases) <= MAX_PATHS, 'selection')
    require(intake.source(item) == placement.relative(root, item['path']), 'scope')
    plan = extraction.build([item])
    require(plan['token'] == extraction_token and not plan['rejected'], 'plan_changed')
    members = {row['index']: row for row in plan['rows'] if not row['directory']}
    require(members, 'empty_container')
    archive = intake.source(item)
    target = dict(path=item['path'], owner=owner, bytes=archive.stat().st_size,
                  sha256=next(iter(members.values()))['outer_sha256'])
    retire = retirement.preview(root, {item['id']: target}, [(item['id'], owner, item['path'])])
    version = retire['items'][0]['version']
    seen, parents, ids, paths, pinned = {}, {}, set(), [], {}
    counts = Counter()
    mapped = set()
    for alias in aliases:
        index = alias['index']
        require(type(index) is int and index in members and alias['id'] and alias['id'] not in ids
                and alias['owner'] and type(alias['timestamp_ns']) is int, 'occurrence')
        ids.add(alias['id'])
        member = members[index]
        require(placement.key(member) == placement.key(alias), 'member_changed')
        mapped.add(index)
        name = conversion.validate(_destination(alias), False, seen, parents)
        fs.check(root / name, output=True)
        decision = alias['decision']
        require(decision in ('keep', 'exclude'), 'decision')
        if decision == 'exclude':
            require(alias.get('review_id') and not alias.get('keeper_id'), 'unapproved_exclusion')
        else:
            sid = alias['keeper_id']
            require(sid in keepers and keepers[sid]['owner'] == alias['owner']
                    and placement.key(keepers[sid]) == placement.key(member), 'keeper_identity')
            if sid not in pinned:
                live = keepers[sid]
                stamp = list(intake.revision(placement.relative(root, live['path'])))
                require(stamp[:2] != version[:2], 'container_is_keeper')
                pinned[sid] = dict(live, version=stamp)
        counts[decision] += 1
        paths.append(dict(alias, destination=name))
    require(mapped == set(members), 'unmapped_member')
    _keepers(root, pinned)
    records = [dict(index=i, name=r['name'], bytes=r['size'], sha256=r['sha256'], member_id=r['id'])
               for i, r in members.items()]
    body = dict(root=str(root), container=target, container_id=item['id'], extraction_token=extraction_token,
                members=records, aliases=paths, keepers=pinned, retirement=retire,
                counts=dict(paths=len(paths), members=len(records), keepers=len(pinned),
                            restore=counts['keep'], excluded=counts['exclude']))
    return dict(body, token=intake.identity(body))


def verify(root, overlay, token):
    require(str(root) == overlay['root'] and token == overlay['token']
            and token == intake.identity({k: v for k, v in overlay.items() if k != 'token'}), 'map_changed')
    _keepers(root, overlay['keepers'])


def pin(root, overlay, token, directory):
    """Publish a new private restore overlay. Verify its content before relying on the map."""
    verify(root, overlay, token)
    fs.locate(directory, output=True)
    require(directory.is_dir() and not directory.is_relative_to(root), 'map_directory')
    path = directory / (token + '.restore.json')
    fs.check(path, output=True)
    require(not os.path.lexists(path), 'collision')
    data = json.dumps(overlay, sort_keys=True).encode()
    extraction.publish(directory, path.name, hashlib.sha256(data).hexdigest(), lambda f: f.write(data))
    require(json.loads(path.read_bytes()) == overlay, 'map_changed')
    return path


def restore(root, overlay, token, directory):
    """Create new independent files in a private empty directory. Never recreate a working .git."""
    verify(root, overlay, token)
    fs.locate(directory, output=True)
    require(directory.is_dir() and directory.resolve() == directory and not any(directory.iterdir())
            and not directory.is_relative_to(root), 'restore_directory')
    written = 0
    for alias in overlay['aliases']:
        if alias['decision'] == 'exclude':
            continue
        name = _destination(alias)
        require(name == alias['destination'], 'map_changed')
        path = directory / name
        fs.check(path, output=True)
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        source = placement.relative(root, overlay['keepers'][alias['keeper_id']]['path'])
        with source.open('rb') as src, path.open('xb') as dst:
            shutil.copyfileobj(src, dst, intake.BLOCK)
        placement.matches(path, alias)
        os.utime(path, ns=(alias['timestamp_ns'], alias['timestamp_ns']))
        written += 1
    return dict(written=written, excluded=overlay['counts']['excluded'], token=token)


def review_container(root, overlay, token, candidate):
    """Read-only decision. A ZIP exclusion never applies to its members."""
    verify(root, overlay, token)
    path = placement.relative(root, candidate['path'])
    placement.matches(path, candidate)
    same = candidate['owner'] == overlay['container']['owner'] and (
        placement.key(overlay['container']) == placement.key(candidate))
    return dict(scope='container', exact=same, eligible_for_exclusion=same,
                overlay=token, exclude_members=False, keep_memberships=True)


def duplicate_preview(root, overlay, token, occurrence_id, staged):
    """Select one staged duplicate, independently from the ZIP and the live keeper."""
    verify(root, overlay, token)
    alias = next((a for a in overlay['aliases'] if a['id'] == occurrence_id), None)
    require(alias and alias['decision'] == 'keep' and alias['owner'] == staged['owner']
            and placement.key(alias) == placement.key(staged), 'member_changed')
    plan = retirement.preview(root, {occurrence_id: staged}, [(occurrence_id, staged['owner'], staged['path'])])
    stamp = plan['items'][0]['version'][:2]
    require(stamp != overlay['retirement']['items'][0]['version'][:2]
            and all(k['version'][:2] != stamp for k in overlay['keepers'].values()), 'live_keeper')
    return dict(plan=plan, token=intake.identity([token, occurrence_id, plan]))
