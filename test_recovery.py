"""Read-only decisions and synthetic restore. No Shell, retirement or live archive."""
import hashlib
import json

import extraction
import intake
import recovery
import snapshot
from test_inventory import Scratch
from test_zip import package


def evidence(data):
    return dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), owner='unit')


class Recovery(Scratch):
    def setUp(self):
        super().setUp()
        self.item_zip = self.item('storage.zip')
        self.members = [('old.mov', b'video'), ('info.json', b'{}'), ('nothing', b'')]
        self.data = package(self.members)
        (self.src / 'storage.zip').write_bytes(self.data)
        self.token = extraction.build([self.item_zip])['token']
        self.keepers = {}
        for i, name in enumerate(('album.mov', 'info.json', 'zero')):
            content = self.members[i][1]
            (self.src / name).write_bytes(content)
            self.keepers[str(i)] = dict(evidence(content), path=name)
        self.aliases = []
        for n, (index, name) in enumerate([(0, 'old.mov'), (0, 'old.mov'), (1, 'info.json'),
                                           (1, '.git/config'), (2, 'empty'), (2, 'other'), (0, 'removed')]):
            row = dict(evidence(self.members[index][1]), id=str(n), index=index, path=name,
                       timestamp_ns=1700000000000000000+n*1000, project='A' if n != 1 else 'B',
                       decision='keep', keeper_id=str(index))
            self.aliases.append(row)
        self.aliases[-1].update(decision='exclude', review_id='prior', keeper_id=None)

    def preview(self):
        return recovery.preview(self.src, self.item_zip, 'unit', self.token, self.aliases, self.keepers)

    def test_many_to_one_restore(self):
        result = self.preview()
        self.assertEqual(result['counts'], dict(paths=7, members=3, keepers=3, restore=6, excluded=1))
        self.assertEqual(self.preview(), result)
        maps = self.src.parent / 'maps'
        maps.mkdir()
        saved = json.loads(recovery.pin(self.src, result, result['token'], maps).read_bytes())
        with self.assertRaisesRegex(intake.Rejected, 'collision'):
            recovery.pin(self.src, result, result['token'], maps)
        (self.src / 'storage.zip').rename(self.src / 'retained-elsewhere.zip')
        self.assertEqual(recovery.restore(self.src, saved, result['token'], self.dest)['written'], 6)
        for alias in result['aliases'][:-1]:
            path = self.dest / alias['destination']
            self.assertEqual(path.read_bytes(), self.members[alias['index']][1])
            self.assertEqual(path.stat().st_mtime_ns, alias['timestamp_ns'])
        self.assertFalse((self.dest / 'A/.git').exists())
        self.assertFalse((self.dest / 'A/removed').exists())
        with self.assertRaisesRegex(intake.Rejected, 'restore_directory'):
            recovery.restore(self.src, saved, result['token'], self.dest)
        saved['aliases'][0]['path'] = 'other'
        with self.assertRaisesRegex(intake.Rejected, 'map_changed'):
            recovery.verify(self.src, saved, result['token'])

    def test_member_is_not_container(self):
        result = self.preview()
        (self.src / 'renamed.zip').write_bytes(self.data)
        args = self.src, result, result['token']
        alias = dict(evidence(self.data), path='renamed.zip')
        record = recovery.review_container(*args, alias)
        self.assertTrue(record['exact'] and record['keep_memberships'])
        self.assertFalse(record['exclude_members'])
        self.assertFalse(recovery.review_container(*args, self.keepers['0'])['eligible_for_exclusion'])
        staged = dict(evidence(b'video'), path='staged.mov')
        (self.src / 'staged.mov').write_bytes(b'video')
        recovery.duplicate_preview(*args, '0', staged)
        with self.assertRaisesRegex(intake.Rejected, 'live_keeper'):
            recovery.duplicate_preview(*args, '0', self.keepers['0'])
        (self.src / 'staged.mov').write_bytes(b'edit!')
        with self.assertRaises(intake.Rejected):
            recovery.duplicate_preview(*args, '0', staged)
        with self.assertRaisesRegex(intake.Rejected, 'member_changed'):
            recovery.duplicate_preview(*args, '6', staged)
        (self.src / 'album.mov').unlink()
        with self.assertRaises(intake.Rejected):
            recovery.review_container(*args, alias)
        with self.assertRaises(intake.Rejected):
            recovery.duplicate_preview(*args, '0', staged)

    def test_invalid_aliases(self):
        for change in [dict(path='../out'), dict(project='A', path='OLD.mov'), dict(owner='wrong'),
                       dict(sha256='0'*64), dict(index=99)]:
            with self.subTest(change=change):
                saved = self.aliases[1]
                self.aliases[1] = dict(saved, **change)
                with self.assertRaises(intake.Rejected):
                    self.preview()
                self.aliases[1] = saved
        self.aliases[4]['sha256'] = '0'*64
        with self.assertRaisesRegex(intake.Rejected, 'member_changed'):
            self.preview()

    def test_mixed_page(self):
        posts = ['kept', 'one', 'two', 'three']
        versions = {}
        for i in range(4):
            data = ''.join(f'<article>{p}</article>' for p in posts[:4-i]).encode()
            versions[i] = dict(evidence(data), page_id='month')
        live = self.src / 'month.html'
        live.write_bytes(data)
        keepers = {3: dict(versions[3], id='filtered', path=live.name)}
        edits = [dict(before=i, after=i+1, review_id=f'review{i}', decision='filter') for i in range(3)]

        def resolve(changes, targets=keepers):
            return snapshot.resolve_page_edits(self.src, versions, changes, targets)

        rows = resolve(edits)
        self.assertEqual([len(r['reviews']) for r in rows], [3, 2, 1, 0])
        self.assertTrue(all(r['keeper_id'] == 'filtered' and not r['restore_original']
                            and not r['exclude_whole_file'] for r in rows))
        for change in (dict(before=2, after=1), dict(before=1, after=3), dict(decision='reverse')):
            conflict = resolve(edits + [dict(edits[1], **change)])
            self.assertEqual([r['action'] for r in conflict[:2]], ['hold', 'hold'])
        self.assertEqual(resolve(edits, {})[0]['reason'], 'missing_keeper')
        self.assertEqual(live.read_bytes(), b'<article>kept</article>')
        live.write_bytes(b'x'*len(data))
        self.assertEqual(resolve(edits)[1]['reason'], 'unverified_keeper')
        live.unlink()
        self.assertEqual(resolve(edits)[0]['action'], 'hold')
