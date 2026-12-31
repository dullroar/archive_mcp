"""MCP-56. Synthetic logical exclusion and private restore. No Recycle Bin calls."""
import json

import intake
import placement
import project_cleanup as cleanup
import recovery
from test_inventory import Scratch


class ProjectCleanup(Scratch):
    def setUp(self):
        super().setUp()
        self.files, self.proofs, self.aliases, self.holds = {}, {}, [], []
        self.maps = self.src.parent / 'maps'
        self.maps.mkdir()
        self.trees = ['site', 'Debug', 'Output', 'cache', 'empty', 'project2']
        (self.src / 'empty').mkdir()
        for sid, path, data, role in [
                ('script', 'site/shared.js', b'family', 'generated_site'),
                ('recipe', 'recipe/shared.js', b'family', 'source'),
                ('program', 'Debug/app.exe', b'1', 'compiler'),
                ('log', 'Debug/chat.log', b'runtime', 'compiler'),
                ('notes', 'Output/comments.docx', b'editorial', 'compiler'),
                ('book', 'book/original.ipynb', b'draft', 'source'),
                ('checkpoint', 'book/checkpoint.ipynb', b'earlier draft', 'cache'),
                ('cache', 'cache/code.pyc', b'generated', 'cache'),
                ('second', 'project2/one.dat', b'1', 'source'),
                ('renamed', 'project2/renamed.dll', b'library', 'installed'),
                ('other', 'vendor/library.dll', b'library', 'installed'),
                ('hold', 'Debug/needed.dll', b'keep', 'compiler'),
                ('lock', 'packages/package-lock.json', b'lock', 'installed'),
                ('manifest', 'packages/package.json', b'manifest', 'installed'),
                ('compressed', 'cache/package.bin', b'7z\xbc\xaf\x27\x1c', 'cache')]:
            file = self.src / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            row = dict(project='Other' if path.startswith('project2/') else 'Book', owner='owner',
                       path=path, bytes=len(data), sha256=intake.digest(file), role=role)
            self.files[sid] = row
            if role != 'source' and sid != 'renamed':
                self.proofs[sid] = dict(record='build-1', occurrence=cleanup.context(row))
        self.holds.append('hold')
        self.aliases.append(dict(self.files['script'], id='alias', path='published/site.js',
                                 keeper_id='script', timestamp_ns=1700000000000000000))

    def preview(self):
        return cleanup.preview(self.src, self.files, self.proofs, self.aliases, self.holds, self.trees)

    def test_private_restore(self):
        plan = self.preview()
        self.assertEqual(plan, self.preview())
        self.assertEqual({sid for sid, r in plan['rows'].items() if r['decision'] == 'exclude'},
                         {'script', 'program', 'cache', 'other'})
        self.assertEqual(plan['projects']['Other']['distinct_files'], 2)
        self.assertEqual(plan['projects']['Other']['unique_bytes'], 8)
        self.assertEqual(plan['projects']['Book']['logical_paths'], 14)
        self.assertEqual(plan['replacements'], {'script': 'recipe'})
        self.assertEqual(plan['compressed_review'], ['compressed'])
        self.assertEqual(plan['directories']['empty']['status'], 'skip_empty')
        self.assertEqual(plan['directories']['site']['status'], 'approved')
        self.assertEqual(plan['directories']['Debug']['status'], 'hold')
        self.assertEqual(plan['rows']['hold']['reason'], 'explicit_hold')
        self.assertEqual(plan['rows']['renamed']['reason'], 'missing_or_mismatched_evidence')
        token = plan['token']
        pinned = cleanup.apply(self.src, plan, token, self.maps)
        saved = json.loads(pinned.read_bytes())
        self.assertTrue(cleanup.suppress(self.src, saved, token, self.files['script']))
        for field, value in [('project', 'Other'), ('owner', 'Other'), ('role', 'source'),
                             ('path', 'recipe/shared.js'), ('sha256', '0'*64), ('bytes', 123)]:
            self.assertFalse(cleanup.suppress(self.src, saved, token, dict(self.files['script'], **{field: value})))
        self.assertFalse(cleanup.suppress(self.src, saved, token, self.files['script'], ['script']))
        self.assertFalse(cleanup.suppress(self.src, saved, token, self.files['renamed']))
        (self.src / 'holding').mkdir()
        moves = cleanup.stage_preview(self.src, saved, token, 'holding')
        journal = self.maps / 'moves.db'
        result = cleanup.stage(self.src, pinned, token, 'holding', moves['token'], journal)
        for sid, row in saved['rows'].items():
            self.assertEqual((self.src / row['path']).exists(), row['decision'] == 'keep')
            self.assertEqual(intake.digest(self.src / result['targets'][sid]['path']), row['sha256'])
        self.assertEqual(len(list((self.src / 'holding').iterdir())), 4)
        receipt = recovery.restore(self.src, saved, token, self.dest)
        self.assertEqual(receipt['excluded'], 4)
        for row in saved['aliases']:
            path = self.dest / row['destination']
            if row['decision'] == 'keep':
                self.assertEqual(intake.digest(path), row['sha256'])
            else:
                self.assertFalse(path.exists())
        self.assertEqual((self.dest / 'Book/recipe/shared.js').read_bytes(), b'family')
        self.assertEqual((self.dest / 'Book/published/site.js').read_bytes(), b'family')
        self.assertFalse((self.dest / 'Book/empty').exists())
        undo = placement.reverse_preview(self.src, moves, result['targets'])
        placement.apply(self.src, undo, undo['token'], journal, result['targets'], [])
        for row in self.files.values():
            self.assertEqual(intake.digest(self.src / row['path']), row['sha256'])

    def test_new_child(self):
        plan = self.preview()
        pinned = cleanup.apply(self.src, plan, plan['token'], self.maps)
        (self.src / 'holding').mkdir()
        moves = cleanup.stage_preview(self.src, plan, plan['token'], 'holding')
        (self.src / 'site/new.txt').write_bytes(b'hold')
        with self.assertRaisesRegex(intake.Rejected, 'stale_preview'):
            cleanup.stage(self.src, pinned, plan['token'], 'holding', moves['token'], self.maps / 'moves.db')
        self.assertFalse(list((self.src / 'holding').iterdir()))
        with self.assertRaisesRegex(intake.Rejected, 'stale_preview'):
            cleanup.apply(self.src, plan, plan['token'], self.maps)
        self.assertEqual(list(self.maps.iterdir()), [pinned])
        self.assertEqual(self.preview()['directories']['site']['status'], 'hold')

    def test_ownership_and_proofs(self):
        self.files['recipe']['owner'] = 'other'
        self.proofs['renamed'] = self.proofs['other']
        plan = self.preview()
        self.assertFalse(plan['replacements'])
        self.assertEqual(plan['rows']['script']['reason'], 'only_surviving_keeper')
        self.assertEqual(plan['rows']['renamed']['decision'], 'keep')
        plan['aliases'][0]['decision'] = 'exclude'
        with self.assertRaisesRegex(intake.Rejected, 'plan_changed'):
            cleanup.apply(self.src, plan, plan['token'], self.maps)
        self.aliases[0]['owner'] = 'other'
        with self.assertRaisesRegex(intake.Rejected, 'alias_mismatch'):
            self.preview()

    def test_edited_bytes(self):
        plan = self.preview()
        (self.src / 'Debug/app.exe').write_bytes(b'2')
        with self.assertRaisesRegex(intake.Rejected, 'changed'):
            cleanup.apply(self.src, plan, plan['token'], self.maps)
        self.assertFalse(list(self.maps.iterdir()))
