"""MCP-31 and MCP-33. No personal paths or data."""
import json
from unittest.mock import patch

import catalog
import placement as move
from intake import Rejected, digest, identity
from test_inventory import Scratch


class Placement(Scratch):
    def setUp(self):
        super().setUp()
        self.original = self.src / 'before.txt'
        self.original.write_bytes(b'original')
        self.sha = digest(self.original)
        self.targets = {'a': dict(path=self.original.name, sha256=self.sha, bytes=8)}
        self.rows = [dict(id=i, primary_id='a', path=self.original.name, sha256=self.sha) for i in ('one', 'two')]
        self.plan = move.preview(self.src, identity('baseline'), self.targets, {'a': 'renamed.txt'})
        self.journal = self.dest / 'state.sqlite'

    def apply(self):
        return move.apply(self.src, self.plan, self.plan['token'], self.journal, self.targets, self.rows)

    def test_interrupt_resume_reverse(self):
        with patch.object(move, '_sync', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.apply()
        result = self.apply()
        self.assertEqual(self.apply(), result)
        self.assertFalse(self.original.exists())
        self.assertEqual([r['history'] for r in result['occurrences']], [['before.txt']] * 2)
        self.assertEqual(result['baseline'], self.plan['baseline'])
        reverse = move.reverse_preview(self.src, self.plan, result['targets'])
        self.assertEqual(reverse['moves'][0]['after'], 'before.txt')
        self.assertFalse(self.original.exists())
        (self.src / 'renamed.txt').write_bytes(b'altered!')
        with self.assertRaisesRegex(Rejected, 'changed'):
            self.apply()

    def test_approval_collision_and_placeholder(self):
        with self.assertRaisesRegex(Rejected, 'plan_changed'):
            move.apply(self.src, self.plan, 'no', self.journal, self.targets, self.rows)
        self.assertFalse(self.journal.exists())
        (self.src / 'renamed.txt').write_bytes(b'existing')
        with self.assertRaisesRegex(Rejected, 'collision'):
            self.apply()
        real = move.fs.check
        def offline(path, **kwargs):
            if path == self.original:
                raise move.fs.Denied('hydration_required')
            return real(path, **kwargs)
        with patch.object(move.fs, 'check', offline), self.assertRaisesRegex(ValueError, 'hydration_required'):
            move.preview(self.src, identity('x'), self.targets, {'a': 'other.txt'})
        self.assertEqual(self.original.read_bytes(), b'original')

    def test_takeout_ledger_join(self):
        baseline = self.dest / 'baseline.csv'
        ledger = self.dest / 'ledger.jsonl'
        baseline.write_text('target_id,path,bytes,sha256\na,before.txt,8,' + self.sha + '\n')
        expected = digest(baseline)
        entry = dict(target_id='a', sha256=self.sha, bytes=8, decision='exclude', basis='private',
                     scope='Google Photos intake', baseline=expected)
        ledger.write_text(json.dumps(entry) + '\n')
        review = move.takeout(baseline, expected, ledger, placements=self.plan['moves'])
        self.assertEqual(review['targets']['a']['path'], 'renamed.txt')
        self.assertNotIn('private', str(review))
        rows = [dict(id=i, size=8, sha256=self.sha, kind='image') for i in ('album-a', 'album-b')]
        rows += [dict(rows[0], id='sidecar', kind='json'), dict(rows[0], id='changed', sha256=identity('other'))]
        evidence = dict(live={'a':'missing'}, complete=True, bin_keys={(8, self.sha)})
        result = move.reconcile(review, rows, **evidence)
        self.assertEqual(result['totals'], dict(skipped=2, retained=2, failed=0, unresolved=0))
        self.assertTrue(result['rows'][0]['bin_match'])
        for state in ['unverified', 'changed', 'missing']:
            self.assertEqual(move.reconcile(review, rows, live={'a':state})['totals']['unresolved'], 2)
        for state in ['restored', 'found_elsewhere', 'verified']:
            self.assertEqual(move.reconcile(review, rows, live={'a':state}, complete=True)['totals']['retained'], 4)
        with ledger.open('a') as f:
            f.write(json.dumps(dict(entry, decision='restore')) + '\n')
        restored = move.takeout(baseline, expected, ledger)
        self.assertEqual(move.reconcile(restored, rows, **evidence)['totals']['retained'], 4)
        with self.assertRaisesRegex(Rejected, 'baseline_changed'):
            move.takeout(baseline, identity('wrong'), ledger)

    def test_browser_exclusions(self):
        applied = self.apply()
        targets = dict(applied['targets'], retired=dict(path='private.txt', sha256=identity('private')))
        rows = self.rows + [dict(id=i, primary_id='retired', path='private.txt', sha256=identity('private'))
                            for i in ('gone1', 'gone2')]
        with self.assertRaisesRegex(Rejected, 'invalid_reference'):
            catalog.publish(self.src, rows, self.targets, {'a'})
        self.assertFalse((self.src / 'catalog.html').exists())
        data = catalog.publish(self.src, rows, targets, {'a'})
        self.assertEqual(len(data['live']), 2)
        self.assertEqual(data['history'], rows)
        page = (self.src / 'catalog.html').read_text(encoding='utf-8')
        self.assertNotIn('private', page)
        self.assertEqual(page.count('href="renamed.txt"'), 2)
        with self.assertRaises(FileExistsError):
            catalog.publish(self.src, rows, targets, {'a'})
