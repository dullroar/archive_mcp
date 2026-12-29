"""Synthetic collection and review data for MCP-41."""
import hashlib
import json
import os
from unittest.mock import patch

import catalog
import collection_move as move
import placement
from intake import Rejected, digest, identity
from test_inventory import Scratch


class Collections(Scratch):
    def setUp(self):
        super().setUp()
        self.changes = {'A': 'new/First', 'B': 'new/Second'}
        self.journal = self.dest / 'moves.sqlite'
        for folder in ('A/sub', 'B', 'new', 'prior'):
            (self.src / folder).mkdir(parents=True)
        self.unrelated = self.src / 'new/other.txt'
        self.unrelated.write_bytes(b'unrelated')
        baseline, ledger = self.dest / 'baseline.csv', self.dest / 'ledger.jsonl'
        baseline.write_bytes(b'baseline')
        ledger.write_bytes(b'ledger')
        self.index = dict(targets={}, active=[], occurrences=[], placements={'outside': 'prior/item'},
                          decisions={'excluded': 'exclude'}, exceptions={'excluded': {'c': 'exclude_image'}},
                          baseline=digest(baseline), ledger=digest(ledger),
                          pins={str(p): digest(p) for p in (baseline, ledger)})
        self.ledger = ledger
        self.add('a', 'A/sub/file')
        self.add('b', 'B/file')
        self.add('outside', 'A/old')
        self.index['targets']['excluded'] = dict(path='B/absent', bytes=0, sha256=identity('excluded'))
        for i, sid in enumerate(('a', 'b', 'a', 'outside', 'excluded', 'excluded')):
            target = self.index['targets'][sid]
            self.index['occurrences'].append(dict(id=str(i), primary_id=sid, album=str(i),
                                                  path=target['path'], sha256=target['sha256'],
                                                  history=['original']))

    def add(self, sid, name):
        data = sid.encode()
        (self.src / self.index['placements'].get(sid, name)).write_bytes(data)
        self.index['targets'][sid] = dict(path=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        self.index['active'].append(sid)

    def preview(self, verification='metadata'):
        return move.preview(self.src, self.changes, self.index, verification=verification)

    def apply(self, plan):
        return move.apply(self.src, plan, plan['token'], self.journal, self.index)

    def test_large_collection_resume(self):
        for i in range(9999):
            self.add(str(i), ('A/sub/' if i % 2 else 'B/') + str(i))
        readonly = self.src / 'A/sub'
        readonly.chmod(0o555)
        original = readonly.stat()

        def restore():
            (readonly if readonly.exists() else self.src / 'new/First/sub').chmod(0o755)
        self.addCleanup(restore)
        collision = self.src / 'new/SECOND'
        collision.mkdir()
        with self.assertRaisesRegex(Rejected, 'collision'):
            self.preview()
        collision.rmdir()
        before = identity(self.index)
        plan = self.preview('sha256')
        self.assertEqual((plan['moved_files'], plan['hashed_files']), (10001, 10002))
        self.assertIn('A/sub', plan['read_only_directories'])
        rename = move._rename
        def stop(src, dst):
            if src.name == 'B':
                raise InterruptedError()
            rename(src, dst)
        with patch.object(move, '_rename', stop), self.assertRaises(InterruptedError):
            self.apply(plan)
        self.assertTrue((self.src / 'new/First/sub/file').exists())
        self.assertTrue((self.src / 'B/file').exists())
        result = self.apply(json.loads(json.dumps(plan)))
        updated = result['index']
        self.assertEqual(identity(self.index), before)
        self.assertEqual(result['sync_status'], 'unknown')
        self.assertEqual(result['verification'], 'sha256')
        self.assertEqual(updated['targets'].keys(), self.index['targets'].keys())
        for sid in updated['active']:
            target = updated['targets'][sid]
            self.assertEqual((self.src / target['path']).read_bytes(), sid.encode())
            self.assertEqual(target['sha256'], self.index['targets'][sid]['sha256'])
        self.assertEqual(self.unrelated.read_bytes(), b'unrelated')
        for field in ('active', 'decisions', 'exceptions', 'pins', 'placements', 'baseline', 'ledger'):
            self.assertEqual(updated[field], self.index[field])
        self.assertEqual(updated['occurrences'][4:], self.index['occurrences'][4:])
        self.assertEqual([r['album'] for r in result['live']], ['0', '1', '2', '3'])
        self.assertEqual([r['path'] for r in result['live']],
                         ['new/First/sub/file', 'new/Second/file', 'new/First/sub/file', 'prior/item'])
        self.assertEqual(result['live'][2]['history'], ['original', 'A/sub/file'])
        self.assertEqual(result['live'][3]['history'], ['original', 'A/old'])
        current = (self.src / 'new/First/sub').stat()
        self.assertEqual(original.st_mode, current.st_mode)
        if os.name == 'nt':
            self.assertEqual(original.st_file_attributes, current.st_file_attributes)

    def test_takeout_and_browser(self):
        baseline = self.dest / 'baseline.csv'
        lines = ['target_id,path,bytes,sha256']
        for sid, row in self.index['targets'].items():
            lines.append(f"{sid},{row['path']},{row['bytes']},{row['sha256']}")
        baseline.write_text('\n'.join(lines) + '\n')
        event = dict(self.index['targets']['excluded'], target_id='excluded', baseline=digest(baseline),
                     scope='Google Photos intake', decision='exclude')
        self.ledger.write_text(json.dumps(event) + '\n')
        self.index.update(placement.takeout(baseline, digest(baseline), self.ledger))
        self.index['pins'] = {str(p): digest(p) for p in (baseline, self.ledger)}
        plan = self.preview('sha256')
        updated = self.apply(plan)['index']
        self.assertEqual(updated['decisions'], {'excluded': 'exclude'})
        self.assertEqual(updated['targets']['outside']['history'], ['A/old'])
        views = catalog.publish(self.src, updated['occurrences'], updated['targets'], updated['active'])
        self.assertEqual(len(views['history']), 6)
        page = (self.src / 'catalog.html').read_text()
        self.assertEqual(page.count('href="new/First/sub/file"'), 2)
        self.assertNotIn('B/absent', page)
        self.assertIn('href="prior/item"', page)

    def test_interrupted_commit_replay_and_reverse(self):
        plan = self.preview()
        self.assertEqual(plan['hashed_files'], 0)
        with patch.object(move, '_sync', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.apply(plan)
        with self.assertRaisesRegex(Rejected, 'placement_changed'):
            move.apply(self.src, plan, plan['token'], self.dest / 'other.sqlite', self.index)
        result = self.apply(plan)
        self.assertEqual(result, self.apply(plan))
        self.assertEqual(result['verification'], 'metadata')
        reverse = move.reverse_preview(self.src, plan, self.index)
        self.assertNotEqual(reverse['token'], plan['token'])
        with self.assertRaisesRegex(Rejected, 'plan_changed'):
            move.apply(self.src, reverse, plan['token'], self.journal, result['index'])
        undone = move.apply(self.src, reverse, reverse['token'], self.journal, result['index'])
        self.assertEqual(undone['live'][0]['path'], 'A/sub/file')
        self.assertEqual(undone['live'][0]['history'], ['original', 'A/sub/file', 'new/First/sub/file'])
        self.assertEqual(undone['live'][3]['path'], 'prior/item')
        self.assertTrue((self.src / 'B/file').exists())

    def test_preflight_all_steps_and_pins(self):
        plan = self.preview()
        collision = self.src / 'new/sEcOnD'
        collision.write_bytes(b'other')
        with self.assertRaisesRegex(Rejected, 'collision'):
            self.apply(plan)
        self.assertEqual(collision.read_bytes(), b'other')
        collision.unlink()
        self.ledger.write_bytes(b'new decision')
        with self.assertRaisesRegex(Rejected, 'pin_changed'):
            self.apply(plan)
        self.ledger.write_bytes(b'ledger')
        (self.src / 'B/extra').touch()
        with self.assertRaisesRegex(Rejected, 'unindexed_file'):
            self.apply(plan)
        (self.src / 'B/extra').unlink()
        (self.src / 'B/empty').mkdir()
        with self.assertRaisesRegex(Rejected, 'plan_changed'):
            self.apply(plan)
        self.assertTrue((self.src / 'A/sub/file').exists())

    def test_approval_index_and_references(self):
        plan = self.preview()
        for journal in (self.src / 'moves.sqlite', self.ledger):
            with self.assertRaisesRegex(Rejected, 'journal_location'):
                move.apply(self.src, plan, plan['token'], journal, self.index)
        with self.assertRaisesRegex(Rejected, 'plan_changed'):
            self.apply(dict(plan, verification='sha256'))
        self.index['placements']['outside'] = 'prior/other'
        with self.assertRaisesRegex(Rejected, 'plan_changed'):
            self.apply(plan)
        self.assertFalse(self.journal.exists())
        self.index['placements']['outside'] = 'prior/item'
        row = self.index['occurrences'][0]
        for change, code in ((dict(id='1'), 'invalid_reference'), (dict(sha256=identity('x')), 'stale_reference'),
                             (dict(path='B/file'), 'stale_path')):
            with patch.dict(row, change), self.assertRaisesRegex(Rejected, code):
                self.preview()
        with patch.dict(self.index, active=['unknown']), self.assertRaises(Rejected):
            self.preview()
        with patch.dict(self.changes, B='NEW/first'), self.assertRaisesRegex(Rejected, 'collision'):
            self.preview()
        with patch.dict(self.changes, B='A/sub/nested'), self.assertRaisesRegex(Rejected, 'collision'):
            self.preview()

    def test_resume_rechecks_completed_tree_and_remaining_destination(self):
        plan = self.preview()
        with patch.object(move, '_sync', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.apply(plan)
        (self.src / 'new/second').mkdir()
        with self.assertRaisesRegex(Rejected, 'collision'):
            self.apply(plan)
        (self.src / 'new/second').rmdir()
        (self.src / 'new/First/sub/file').write_bytes(b'changed')
        with self.assertRaisesRegex(Rejected, 'changed'):
            self.apply(plan)
        self.assertTrue((self.src / 'B/file').exists())

    def test_offline_cross_volume_and_no_replace(self):
        real = move.fs.check
        def offline(path, **kw):
            if path == self.src / 'B/file':
                self.assertTrue(kw['discover'])
                raise move.fs.Denied('hydration_required')
            return real(path, **kw)
        with patch.object(move.fs, 'check', offline), self.assertRaisesRegex(ValueError, 'hydration_required'):
            self.preview('sha256')
        directory = move._directory
        def volume(path):
            dev, ino, ro = directory(path)
            return [dev + int(path == self.src / 'new'), ino, ro]
        with patch.object(move, '_directory', volume), self.assertRaisesRegex(Rejected, 'cross_volume'):
            self.preview()
        dest = self.src / 'new/First'
        dest.mkdir()
        with self.assertRaises(OSError):
            move._rename(self.src / 'A', dest)
        self.assertTrue((self.src / 'A/sub/file').exists())

    def test_metadata_is_not_a_byte_check(self):
        plan = self.preview('sha256')
        path = self.src / 'prior/item'
        info = path.stat()
        path.write_bytes(b'altered')
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(self.preview()['hashed_files'], 0)
        with self.assertRaisesRegex(Rejected, 'changed'):
            self.apply(plan)
        self.assertTrue((self.src / 'A').exists())
