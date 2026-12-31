"""MCP-59. Synthetic project decisions and unrelated material."""
import hashlib
import io
import tarfile

import inventories
from project_review import compare, from_archive
from test_inventory import Scratch
from test_zip import package

RULE = dict(rule_id='review-1', revision=1, project='Atlas', aliases=['Orion'],
            roots=['old', 'new'], distinctive_paths=['src/chart.cs'], exceptions=['private.csv'],
            action='exclude')


def loose(entries, name='tree'):
    return dict(name=name, root='new', complete=True,
                files=[dict(path=p, size=len(b), sha256=hashlib.sha256(b).hexdigest()) for p, b in entries])


class Projects(Scratch):
    def test_versions(self):
        common = [('Atlas.sln', b'Atlas')] + [(f'src/unit{i}.cs', str(i).encode()) for i in range(206)]
        old = common + [('old.cs', b'removed')]
        new = common + [('new.cs', b'new'), ('runtime.log', b'keep')]
        (self.src / 'old.zip').write_bytes(package(old))
        with tarfile.open(self.src / 'renamed.txz', 'w:xz') as stream:
            for name, data in new:
                entry = tarfile.TarInfo('Atlas-backup-2026-01-02/' + name)
                entry.size = len(data)
                stream.addfile(entry, io.BytesIO(data))
        items = [self.item(n) for n in ('old.zip', 'renamed.txz')]
        before = {p: p.read_bytes() for p in self.src.iterdir()}
        report = inventories.inventory(items, True)
        self.assertTrue(report['content_verified'], report['errors'])
        left = from_archive(report, 'old.zip', 'old', 'old.zip')
        right = from_archive(report, 'renamed.txz', 'new', 'renamed.txz')
        self.assertNotEqual(left.container_sha256, right.container_sha256)
        self.assertEqual((len(left.files), len(right.files)), (208, 209))
        result = compare([RULE], left, right)
        self.assertEqual(result, compare([RULE], left, right))
        self.assertEqual(result['classification'], 'confirmed_alternate')
        self.assertEqual(result['distinct_matches'], 207)
        self.assertEqual(len(result['proposed_exclusions']), 207)
        self.assertEqual(result['coverage'], dict(reference=207/208, candidate=207/208))
        self.assertFalse(result['exclude_container'])
        self.assertTrue(any(p.endswith('runtime.log') for p in result['retain']))
        self.assertEqual(compare([RULE], left, left)['classification'], 'exact_container')
        copy = loose(new[1:] + [('src/renamed.sln', b'Atlas')], 'Orion-20260202')
        result = compare([RULE], left, copy)
        self.assertEqual(result['classification'], 'confirmed_alternate')
        self.assertTrue(result['evidence_for']['name_hint'])
        self.assertEqual(result['retain'], ['new.cs', 'runtime.log'])
        for partial in (dict(report, rows=report['rows'][:-1]), inventories.inventory(items)):
            invalid = from_archive(partial, 'renamed.txz', 'new', 'renamed.txz')
            self.assertFalse(invalid.complete)
            self.assertIn('incomplete_evidence', compare([RULE], left, invalid)['conflicts'])
        self.assertEqual(before, {p: p.read_bytes() for p in self.src.iterdir()})
        self.assertFalse(list(self.dest.iterdir()))

    def test_reviews(self):
        files = [('Atlas.sln', b'a'), ('src/chart.cs', b'b'), ('src/route.cs', b'c')]
        generic = [('node_modules/shared.js', b'd'), ('templates/card.cs', b'e'),
                   ('obj/out.dll', b'f'), ('README.md', b'g'), ('main.py', b'h')]
        left = loose(files + generic)
        cases = [
            (loose([('different.py', b'other')], 'Atlas.zip'), 'possible_relationship'),
            (loose([('Orion.sln', b'other')]), 'possible_relationship'),
            (loose([('post.html', b'post')], 'Atlas.html'), 'possible_relationship'),
            (loose(generic, 'web-site'), 'unrelated'),
            (loose(files[:1]), 'possible_relationship'),
            (loose([('runtime.log', b'a')]), 'unrelated'),
        ]
        for candidate, expected in cases:
            result = compare([RULE], left, candidate)
            self.assertEqual(result['classification'], expected)
            self.assertEqual(result['review_required'], expected == 'possible_relationship')
            self.assertFalse(result['proposed_exclusions'])
        other = [('blog.html', b'a'), ('personal.log', b'b'), ('private.csv', b'c'),
                 ('notes.docx', b'z'), ('elsewhere.png', b'photo')]
        mixed = loose(files + other, 'Takeout')
        result = compare([RULE], left, mixed)
        self.assertEqual(result['classification'], 'possible_relationship')
        self.assertFalse(result['proposed_exclusions'])
        mixed = loose(files + other[:-1], 'Takeout')
        result = compare([RULE], left, mixed)
        self.assertEqual(result['classification'], 'confirmed_alternate')
        self.assertEqual(result['retain'], sorted(p for p, _ in other[:-1]))
        reverse = dict(RULE, revision=2, action='reverse')
        result = compare([reverse, RULE], left, mixed)
        self.assertEqual(result['decision_history'], [RULE, reverse])
        self.assertEqual(result['action'], 'reverse')
        self.assertFalse(result['proposed_exclusions'])
        self.assertEqual(len(result['retain']), 7)

    def test_holds(self):
        files = [('Atlas.sln', b'a'), ('src/chart.cs', b'b'), ('src/route.cs', b'c')]
        left = loose(files)
        for rules, candidate, code in [
                ([RULE], dict(left, root='outside'), 'outside_scope'),
                ([RULE], dict(left, complete=False), 'incomplete_evidence'),
                ([RULE], loose(files + [('more.cs', b'a')]), 'ambiguous_overlap'),
                ([RULE], loose(files + [('ATLAS.sln', b'x')]), 'path_collision'),
                ([RULE], loose(files + [('../other', b'd')]), 'unsafe_path'),
                ([RULE, dict(RULE, action='retain')], left, 'conflicting_decisions'),
                ([dict(RULE, action='reverse')], left, 'missing_history')]:
            result = compare(rules, left, candidate)
            self.assertTrue(result['review_required'])
            self.assertIn(code, result['conflicts'])
            self.assertEqual(result['classification'], 'insufficient_evidence')
            self.assertFalse(result['proposed_exclusions'])
        result = compare([RULE], dict(left, container_sha256='0'*64),
                         dict(loose(files[1:]), container_sha256='0'*64))
        self.assertIn('container_contradiction', result['conflicts'])
