"""MCP-59. Pure, scoped decision reports over supplied inventories. No filesystem access."""
from collections import Counter, defaultdict
import re
from typing import Annotated, Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field

from intake import Rejected, component, identity, require

Digest = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
Name = Annotated[str, Field(min_length=1, max_length=2048)]
Names = Annotated[list[Name], Field(max_length=1000)]


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Decision(Record):
    rule_id: Name
    revision: int = Field(ge=1)
    project: Name
    aliases: Names
    roots: Annotated[Names, Field(min_length=1)]
    distinctive_paths: Names
    exceptions: Names
    action: Literal['exclude', 'retain', 'reverse']


class File(Record):
    path: Name
    sha256: Digest | None
    size: int = Field(ge=0)


class Inventory(Record):
    root: Name
    name: Name
    container_sha256: Digest | None = None
    complete: bool
    files: Annotated[list[File], Field(max_length=100000)]


def from_archive(result, item_id, root, name):
    """Accept a complete set of pages for one item. A partial page cannot confirm a match."""
    report = next(a for a in result['archives'] if a['id'] == item_id)
    rows = [r for r in result['rows'] if r['source_id'] == item_id]
    valid = (report['complete'] and report['content_verified'] and len(rows) == report['entries']
             and {r['ordinal'] for r in rows} == set(range(report['entries']))
             and all(r['outer_sha256'] == report['sha256'] and not r['issues'] for r in rows)
             and all(r['safe_path'] and r['bytes_read_for_hash'] and r.get('sha256')
                     for r in rows if r['kind'] == 'file'))
    files = [File(path=r['safe_path'], sha256=r.get('sha256'), size=r['size'])
             for r in rows if r['kind'] == 'file' and r.get('safe_path')]
    return Inventory(root=root, name=name, container_sha256=report['sha256'], complete=valid, files=files)


WEAK_DIRS = {'node_modules', 'vendor', 'packages', 'bin', 'obj', 'build', 'dist', 'target',
             '.git', '.venv', 'dependencies', 'templates', 'template', 'third_party', 'lib64', 'bower_components', '__pycache__'}
GENERIC = {'readme', 'license', 'notice', 'index', 'main', 'program', 'setup', 'makefile',
           'package', 'package-lock', 'requirements', 'changelog', 'template', 'common', 'config'}
PERSONAL = {'.log', '.txt', '.pdf', '.doc', '.docx', '.odt', '.md', '.rtf', '.html', '.htm'}
BACKUP = re.compile(r'(?:[ ._-]+(?:backup|copy|bak|(?:19|20)\d\d[._-]?\d\d[._-]?\d\d))+$')


def fold(value):
    return unicodedata.normalize('NFC', value).casefold()


def clean(path):
    parts = path.split('/')
    require(len(parts) <= 128, 'depth')
    return '/'.join(fold(component(p)) for p in parts)


def label(name):
    stem = fold(name.split('/')[-1])
    for suffix in ('.tar.xz', '.tar.gz', '.txz', '.zip', '.7z', '.sln', '.slnx', '.html', '.htm', '.md', '.log'):
        stem = stem.removesuffix(suffix)
    return BACKUP.sub('', stem)


def classify(path, exceptions):
    *folders, name = path.split('/')
    if (any(path == ex or path.endswith('/' + ex) for ex in exceptions)
            or any(name.endswith(ext) for ext in PERSONAL)):
        return 'exception'
    if (set(folders) & WEAK_DIRS or name.split('.')[0] in GENERIC or
            name.endswith(('.exe', '.dll', '.pyc', '.obj', '.class', '.min.js', '.pdb'))):
        return 'weak'
    return 'source'


def index(inventory, exceptions):
    paths, by_hash, protected, conflicts = {}, defaultdict(list), [], []
    for row in inventory.files:
        try:
            path = clean(row.path)
        except Rejected as exc:
            conflicts.append(str(exc))
            continue
        if path in paths:
            conflicts.append('path_collision')
        paths[path] = row
        kind = classify(path, exceptions)
        if kind == 'exception':
            protected.append(row.path)
        elif kind == 'source' and row.size and row.sha256:
            by_hash[(row.size, row.sha256)].append(path)
    return paths, by_hash, protected, conflicts


def compare(history, reference, candidate):
    """Compare typed inventories. Passing a newer revision supersedes the earlier decision."""
    decisions = [Decision.model_validate(d) for d in history]
    require(0 < len(decisions) <= 1000, 'decision_limit')
    decisions.sort(key=lambda d: (d.revision, identity(d.model_dump())))
    rule = decisions[-1]
    reference, candidate = map(Inventory.model_validate, (reference, candidate))
    aliases = {label(n) for n in [rule.project, *rule.aliases]}
    anchors = {clean(n) for n in rule.distinctive_paths}
    exceptions = {clean(n) for n in rule.exceptions}
    left, a, _, conflicts = index(reference, exceptions)
    right, b, protected, other = index(candidate, exceptions)
    conflicts.extend(other)
    if (len({(d.rule_id, d.project) for d in decisions}) != 1 or
            len({d.revision for d in decisions}) != len(decisions)):
        conflicts.append('conflicting_decisions')
    if reference.root not in rule.roots or candidate.root not in rule.roots:
        conflicts.append('outside_scope')
    if rule.action == 'reverse' and len(decisions) == 1:
        conflicts.append('missing_history')
    if any(not group.complete or not group.files or any(not f.sha256 for f in group.files)
           for group in (reference, candidate)):
        conflicts.append('incomplete_evidence')
    shared = sorted(a.keys() & b.keys())
    if any(len(a[k]) > 1 or len(b[k]) > 1 for k in shared):
        conflicts.append('ambiguous_overlap')

    matches, strong, suffixes = [], [], Counter()
    for key in shared:
        if len(a[key]) != 1 or len(b[key]) != 1:
            continue
        src, dst = a[key][0], b[key][0]
        matches.append(dict(reference=left[src].path, candidate=right[dst].path))
        if ((src.endswith(('.sln', '.slnx')) and label(src) in aliases) or
                any(src == anchor or src.endswith('/' + anchor) for anchor in anchors)):
            strong.append(left[src].path)
        if src.split('/')[-2:] == dst.split('/')[-2:] and '/' in src and '/' in dst:
            suffixes['stable_paths'] += 1
    changed = sorted(right[p].path for p in left.keys() & right.keys()
                     if left[p].sha256 != right[p].sha256)
    count = len(matches)
    counts = [sum(map(len, group.values())) for group in (a, b)]
    coverage = [count / max(n, 1) for n in counts]
    exact = bool(reference.container_sha256 and reference.container_sha256 == candidate.container_sha256)
    if exact and {(p, r.size, r.sha256) for p, r in left.items()} != {
            (p, r.size, r.sha256) for p, r in right.items()}:
        conflicts.append('container_contradiction')
    name_hint = label(candidate.name) in aliases
    named_solution = any(path.endswith(('.sln', '.slnx')) and label(path) in aliases for path in right)
    if conflicts:
        outcome = 'insufficient_evidence'
    elif exact:
        outcome = 'exact_container'
    elif (strong and count >= 2 and min(coverage) >= .8
          and (len(strong) >= 2 or suffixes['stable_paths'] >= 2)):
        outcome = 'confirmed_alternate'
    elif count or name_hint or named_solution:
        outcome = 'possible_relationship'
    else:
        outcome = 'unrelated'
    confirmed = outcome in ('confirmed_alternate', 'exact_container')
    proposed = sorted(m['candidate'] for m in matches) if confirmed and rule.action == 'exclude' else []
    retained = sorted(set(r.path for r in candidate.files).difference(proposed))
    return dict(rule_id=rule.rule_id, revision=rule.revision, scope=rule.roots, action=rule.action,
                reference_root=reference.root, candidate_root=candidate.root,
                decision_history=[d.model_dump() for d in decisions], classification=outcome,
                review_required=outcome in ('possible_relationship', 'insufficient_evidence'),
                conflicts=sorted(set(conflicts)), matching_paths=matches, distinct_matches=count,
                coverage=dict(reference=coverage[0], candidate=coverage[1]),
                evidence_for=dict(same_container=exact, name_hint=name_hint, named_solution=named_solution,
                                  distinctive_paths=sorted(strong), stable_paths=suffixes['stable_paths']),
                evidence_against=dict(unmatched_reference=counts[0]-count, unmatched_candidate=counts[1]-count,
                                      changed_paths=changed, exceptions=sorted(protected), no_distinctive_match=not strong),
                proposed_exclusions=proposed, retain=retained, exclude_container=False)
