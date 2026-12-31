"""MCP-56. Host-only exclusion preview and verified clean restore. No deletion."""
from collections import defaultdict
import json
import os
import stat

import conversion
import intake
from intake import require
import mcp_fs_policy as fs
import placement
import recovery

LIMIT = 100000
# Positive evidence comes from a reviewed build or install record, never from a directory name.
PRODUCTS = {
    'compiler': {'.exe', '.dll', '.o', '.obj', '.pdb', '.so', '.lib', '.class', '.a', '.wasm'},
    'cache': {'.pyc', '.pyo', '.cache', '.tsbuildinfo'},
    'installed': {'.js', '.mjs', '.cjs', '.css', '.dll', '.so', '.lib', '.wasm', '.jar'},
    'generated_site': {'.js', '.mjs', '.css'},
}
PACKED = {'.zip', '.7z', '.rar', '.xz', '.gz', '.tgz', '.bz2', '.txz', '.tar', '.zst',
          '.tbz2', '.cab', '.cpio', '.lzma', '.zipx', '.jar', '.whl'}
REVISIONS = {'.git', '.hg', '.svn', '.ipynb_checkpoints', 'revisions'}


def context(row):
    """A suppression key describes one occurrence. It cannot cross projects or paths."""
    size, digest = placement.key(row)
    return dict(owner=row['owner'], project=row['project'], path=row['path'],
                role=row['role'], bytes=size, sha256=digest)


def inspect(root, row, proof, held):
    path = placement.relative(root, row['path'])
    info = intake.plain(path)
    require(info.st_ino and stat.S_ISREG(info.st_mode), 'file_identity')
    stamp = list(intake.revision(path))
    placement.matches(path, row)
    header = conversion.header(path)
    require(stamp == list(intake.revision(path)), 'changed')
    suffix = path.suffix.casefold()
    packed = (suffix in PACKED or bool(conversion.detect(header)) or
              any(header.startswith(magic) for magic in conversion.MAGIC))
    role = row['role']
    if held:
        reason = 'explicit_hold'
    elif packed:
        reason = 'compressed_review'
    elif info.st_nlink != 1:
        reason = 'shared_file_identity'
    elif REVISIONS.intersection(row['path'].casefold().split('/')):
        reason = 'revision'
    elif suffix not in PRODUCTS.get(role, set()):
        reason = 'protected_or_unclassified'
    elif (not proof or not isinstance(proof.get('record'), str) or not proof['record'].strip()
          or proof.get('occurrence') != context(row)):
        reason = 'missing_or_mismatched_evidence'
    else:
        reason = 'verified_product'
    return dict(**context(row), version=stamp, reason=reason, compressed=packed,
                decision='exclude' if reason == 'verified_product' else 'keep')


def directories(root, trees, decisions):
    """Inventory every child, including unknown entries. A partial tree stays in place."""
    results = {}
    remaining = LIMIT

    def walk(name):
        nonlocal remaining
        require(len(name.split('/')) <= 64 and name not in results, 'tree_selection')
        path = placement.relative(root, name)
        require(stat.S_ISDIR(intake.plain(path).st_mode), 'expected_directory')
        version = list(intake.revision(path))
        children = []
        for child in path.iterdir():
            remaining -= 1
            require(remaining >= 0, 'tree_limit')
            children.append(intake.component(child.name))
        approved = bool(children)
        for child in sorted(children):
            sub = name + '/' + child
            fs.check(root / sub, discover=True)
            info = intake.plain(root / sub)
            if stat.S_ISDIR(info.st_mode):
                eligible = walk(sub)
            else:
                eligible = decisions.get(sub) == 'exclude'
            approved = approved and eligible
        require(version == list(intake.revision(path)), 'tree_changed')
        results[name] = dict(children=sorted(children), version=version,
                             status='approved' if approved else 'hold' if children else 'skip_empty')
        return approved

    for tree in sorted(trees):
        walk(tree)
    return results


def preview(root, files, proofs, aliases, holds, trees):
    """Read a complete, owner-scoped physical inventory and additional logical aliases."""
    require(root.is_absolute() and '..' not in root.parts, 'absolute_path')
    fs.locate(root, roots=[root])
    require(not fs.selection_options()['allow_hydration'], 'no_hydration')
    require(len(files) + len(aliases) <= LIMIT and len(trees) <= 1000, 'selection')
    require(set(proofs) <= files.keys() and set(holds) <= files.keys(), 'unknown_id')
    require(len({p.casefold() for p in trees}) == len(trees), 'tree_selection')
    rows, seen, parents = {}, {}, {}
    available = {}
    for sid, source in sorted(files.items()):
        require(sid and source['owner'] and source['project'], 'scope')
        name = conversion.validate(source['path'], False, seen, parents)
        require(name == source['path'], 'unsafe_path')
        row = inspect(root, source, proofs.get(sid), sid in holds)
        rows[sid] = row
        if row['decision'] == 'keep':
            available.setdefault((row['owner'], placement.key(row)), sid)

    # Never lose a retained alias. Prefer an already retained identical file of the same owner.
    replacements = {}
    for alias in sorted(aliases, key=lambda a: a['id']):
        sid = alias['keeper_id']
        require(sid in rows and alias['owner'] == rows[sid]['owner']
                and placement.key(alias) == placement.key(rows[sid]), 'alias_mismatch')
        row = rows[sid]
        if row['decision'] == 'exclude':
            key = row['owner'], placement.key(row)
            if key in available:
                replacements[sid] = available[key]
            else:
                row.update(decision='keep', reason='only_surviving_keeper')
                available[key] = sid

    decisions = {row['path']: row['decision'] for row in rows.values()}
    folders = directories(root, trees, decisions)
    keepers = {sid: row for sid, row in rows.items() if row['decision'] == 'keep'}
    logical, ids, seen, parents = [], set(), {}, {}
    projects = defaultdict(list)
    rules = []

    def add(alias):
        require(alias['id'] and alias['id'] not in ids and type(alias['timestamp_ns']) is int, 'alias')
        ids.add(alias['id'])
        name = recovery._destination(alias)
        require(conversion.validate(name, False, seen, parents) == name, 'unsafe_path')
        logical.append(dict(alias, destination=name))
        projects[alias['project']].append(alias)

    for sid, row in rows.items():
        keep = row['decision'] == 'keep'
        add(dict(id=sid, **context(row), keeper_id=sid if keep else None,
                 decision=row['decision'], timestamp_ns=row['version'][3]))
        if not keep:
            rules.append(dict(id=sid, occurrence=context(row), record=proofs[sid]['record']))
    for alias in sorted(aliases, key=lambda a: a['id']):
        sid = alias['keeper_id']
        add(dict(alias, decision='keep', keeper_id=replacements.get(sid, sid)))
    totals = {}
    for project, paths in projects.items():
        excluded = [p for p in paths if p['decision'] == 'exclude']
        totals[project] = dict(logical_paths=len(paths),
                               distinct_files=len({tuple(rows[p['id']]['version'][:2])
                                                   for p in paths if p['id'] in rows}),
                               unique_bytes=sum(size for size, _ in set(map(placement.key, paths))),
                               excluded_paths=len(excluded),
                               excluded_bytes=sum(p['bytes'] for p in excluded))
    body = dict(root=str(root), files=files, proofs=proofs, holds=sorted(holds), trees=sorted(trees),
                supplied_aliases=aliases, rows=rows, directories=folders, projects=totals,
                replacements=replacements, rules=rules, aliases=logical, keepers=keepers,
                compressed_review=[sid for sid, r in rows.items() if r['compressed']],
                counts=dict(excluded=len(rules), restore=len(logical)-len(rules)))
    return dict(body, token=intake.identity(body))


def review_again(root, plan, token):
    """Reject stale evidence and new children before committing the logical exclusions."""
    require(plan['token'] == token == intake.identity({k: v for k, v in plan.items() if k != 'token'}),
            'plan_changed')
    current = preview(root, plan['files'], plan['proofs'], plan['supplied_aliases'],
                      plan['holds'], plan['trees'])
    require(current == plan, 'stale_preview')
    return current


def apply(root, plan, token, directory):
    """Publish the reviewed restore map outside the source tree. Never remove originals."""
    require(directory.is_absolute() and '..' not in directory.parts, 'absolute_path')
    checked = review_again(root, plan, token)
    return recovery.pin(root, checked, token, directory)


def suppress(root, saved, token, candidate, holds=()):
    """Test a future input against this pinned scope and its actual bytes."""
    recovery.verify(root, saved, token)
    key = context(candidate)
    if not any(rule['id'] not in holds and rule['occurrence'] == key for rule in saved['rules']):
        return False
    proof = dict(occurrence=key, record='previously approved')
    return inspect(root, candidate, proof, False)['decision'] == 'exclude'


def stage_preview(root, saved, token, holding):
    """Optional second approval. Move individual products only, never their directories."""
    review_again(root, saved, token)
    require(0 < len(saved['rules']) <= 10000, 'stage_limit')
    folder = placement.relative(root, holding)
    require(stat.S_ISDIR(intake.plain(folder).st_mode) and not any(folder.iterdir()), 'holding_directory')
    require(all(not folder.is_relative_to(root / tree) for tree in saved['trees']), 'holding_scope')
    changes = {r['id']: holding + '/' + intake.identity([token, r['id']]) + '.bin'
               for r in saved['rules']}
    return placement.preview(root, token, saved['rows'], changes)


def stage(root, pinned, token, holding, approved_stage, journal):
    """Recheck the pinned map and directory snapshots before a reversible local move."""
    require(all(p.is_absolute() and '..' not in p.parts for p in (pinned, journal)), 'absolute_path')
    fs.locate(pinned)
    require(pinned.name == token + '.restore.json' and not pinned.is_relative_to(root), 'map_location')
    with pinned.open(encoding='utf8') as stream:
        saved = json.load(stream)
    moves = stage_preview(root, saved, token, holding)
    require(moves['token'] == approved_stage, 'stage_changed')
    fs.locate(journal, output=True)
    require(not os.path.lexists(journal), 'use_existing_journal_for_resume')
    return placement.apply(root, moves, approved_stage, journal, saved['rows'], [])
