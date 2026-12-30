"""Use synthetic files and fake Shell entries. Never write to a system bin."""
import asyncio
import time
import zipfile
from pathlib import PureWindowsPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import host
import intake
import mcp_fs_policy as fs
import packing
import retirement
import snapshot
from test_inventory import Scratch


class ArchiveWorkflows(Scratch):
    def setUp(self):
        super().setUp()
        self.path = self.src / 'one.txt'
        self.path.write_bytes(b'one')
        self.item = dict(path=self.path.name, owner='one', bytes=3, sha256=intake.digest(self.path))
        self.targets = {'one': self.item}
        self.selection = [('one', 'one', 'one.txt')]

    def test_create(self):
        args = [dict(id='one', root='test', path='one.txt', member='sub/a.txt')]
        preview = packing.create(args, 'result.zip', 'deflate')
        self.assertEqual(list(self.dest.iterdir()), [])
        self.path.write_bytes(b'two')
        with self.assertRaisesRegex(intake.Rejected, 'plan_changed'):
            packing.create(args, 'result.zip', 'deflate', preview['token'])
        result = packing.create(args, 'result.zip', 'store')
        packed = packing.create(args, 'result.zip', 'store', result['token'])
        with zipfile.ZipFile(self.dest / 'result.zip') as archive:
            self.assertEqual(archive.read('sub/a.txt'), b'two')
        self.assertEqual(packed['sha256'], intake.digest(self.dest / 'result.zip'))
        with self.assertRaisesRegex(intake.Rejected, 'collision'):
            packing.create(args, 'result.zip', 'store')
        with self.assertRaisesRegex(intake.Rejected, 'unsafe_path'):
            packing.create([dict(args[0], member='../outside')], 'bad.zip', 'store')
        with self.assertRaisesRegex(intake.Rejected, 'member_collision'):
            packing.create(args + [dict(args[0], id='two', member='SUB/A.txt')], 'bad.zip', 'store')

    def test_mcp_44(self):
        drive = PureWindowsPath('X:/data')
        for answer, code in [(OSError(), 'volume_inventory_unavailable'), (({}, {}), 'volume_inventory_empty'),
                             (({'C': 'local'}, {}), 'path_denied'), (({'X': 'local'}, {}), None)]:
            with patch.object(fs, '_windows', side_effect=[answer]), patch.object(fs.os, 'name', 'nt'):
                if code:
                    with self.assertRaisesRegex(fs.Denied, code):
                        fs._local(drive, {})
                else:
                    self.assertEqual(fs._local(drive, {}), drive)

    def test_mcp_51(self):
        path = PureWindowsPath('X:/album/item.wmv')
        for size in (2**31 - 1, 2**31, 2**32, 2**32 + 101185684):
            row = dict(version=[1, 2, size, 0, 0], bytes=size)
            entry = {'System.Size': size, 'Size': size & 0xffffffff, 'directory': str(path.parent),
                     'name': path.name, 'file_id': [1, 2], 'recovery': 'bin-id', 'deleted': 100}
            old = dict(entry, deleted=90)
            check = retirement.verify_entry(row, path, [old, entry], 100, 120)
            self.assertEqual(check['status'], 'confirmed')
            for bad in [old, dict(entry, directory='Y:/album'), dict(entry, file_id=[1, 3]),
                        dict(entry, **{'System.Size': None}), dict(entry, **{'System.Size': size - 1}),
                        {k: v for k, v in entry.items() if k != 'System.Size'}]:
                self.assertEqual(retirement.verify_entry(row, path, [bad], 100, 120)['status'], 'unresolved')

    def test_mcp_47(self):
        plan = retirement.preview(self.src, self.targets, self.selection)
        bin_items = []

        def recycle(path, row):
            path.rename(self.dest / 'saved')
            bin_items.append({'System.Size': 3, 'name': path.name, 'directory': str(path.parent),
                              'deleted': time.time(), 'file_id': row['version'][:2], 'recovery': 'saved'})

        backend = SimpleNamespace(entries=lambda path: bin_items, recycle=recycle)
        args = (self.src, self.targets, plan, plan['token'], self.dest)
        result = retirement.apply(*args, backend=backend)
        self.assertEqual(len(result['exclusions']), 1)
        self.path.write_bytes(b'new')
        self.assertEqual(retirement.apply(*args, backend=backend), result)
        self.assertEqual(self.path.read_bytes(), b'new')

    def test_no_implicit_expansion(self):
        self.item['protected'] = True
        with self.assertRaisesRegex(intake.Rejected, 'scope'):
            retirement.preview(self.src, self.targets, self.selection)
        self.item['protected'] = False
        with self.assertRaisesRegex(intake.Rejected, 'scope'):
            retirement.preview(self.src, self.targets, [('one', 'two', 'one.txt')])
        plan = retirement.preview(self.src, self.targets, self.selection)
        self.path.write_bytes(b'two')
        with self.assertRaises(intake.Rejected):
            retirement.apply(self.src, self.targets, plan, plan['token'], self.dest, backend=object())

    def test_interruption(self):
        plan = retirement.preview(self.src, self.targets, self.selection)
        args = (self.src, self.targets, plan, plan['token'], self.dest)

        def stop(path, row):
            raise OSError('interrupted')

        backend = SimpleNamespace(entries=lambda path: [], recycle=stop)
        with self.assertRaises(OSError):
            retirement.apply(*args, backend=backend)
        result = retirement.apply(*args, backend=backend)
        self.assertEqual(result['unresolved'], ['one'])
        self.assertFalse(result['exclusions'])

    def test_mcp_42_43_48(self):
        rows = [dict(id=i, primary_id='one', collection=str(i), path=self.item['path'],
                     sha256=self.item['sha256']) for i in ('a', 'b', 'c')]
        move = dict(self.item, before='one.txt', after='filed.txt', target_id='one')
        filed = self.path.rename(self.src / move['after'])
        args = self.src, self.targets, rows, [move]
        before = snapshot.project(*args, [], scope='archive')
        self.assertEqual(len(before['live']), 3)
        self.assertEqual(len(before['reverse']), 1)
        with self.assertRaisesRegex(intake.Rejected, 'stale_placement'):
            snapshot.project(*args[:3], [move, move], [], scope='archive')
        groups = [dict(id='one', title='<x>', kind='event', sources=[
            dict(id='a', owner='one', evidence='source', relationship='member', original_name='A&B',
                 precision='month', certainty='uncertain', related_ids=['b', 'other'])])]
        page = snapshot.pages(before, groups)
        self.assertIn('&lt;x&gt;', page['pages']['one'])
        self.assertIn('href="filed.txt"', page['pages']['one'])
        self.assertEqual(page['unresolved'], [dict(group='one', source='other')])
        filed.write_bytes(b'two')
        self.assertEqual(snapshot.project(*args, [], scope='archive')['held'], ['one'])
        filed.unlink()
        decision = dict(move, scope='archive', original='one.txt', path='filed.txt', decision='exclude',
                        confirmation='confirmed')
        self.assertEqual(snapshot.project(*args, [decision], scope='other')['unverified_absences'], ['one'])
        after = snapshot.project(*args, [decision], scope='archive')
        self.assertEqual(after['retired'], ['one'])
        self.assertFalse(after['live'] or after['reverse'] or snapshot.pages(after, groups)['pages'])
        self.assertEqual(len(after['restore']), 1)
        self.assertEqual(len(before['live']), 3)
        self.assertTrue(all(row['action'] == 'exclude' for row in after['takeout']))
        restored = snapshot.project(*args, [decision, dict(decision, decision='restore')], scope='archive')
        self.assertEqual(restored['reversals'], ['one'])
        self.assertEqual(restored['held'], ['one'])

    def test_pandoc_text(self):
        info = SimpleNamespace(server_info=SimpleNamespace(version='1'), protocol_version='test')
        schema = SimpleNamespace(input_schema={}, output_schema=None)
        text = SimpleNamespace(text='Written to out.md')
        result = SimpleNamespace(is_error=False, structured_content=None, content=[text])
        client = SimpleNamespace(call_tool=AsyncMock(return_value=result))
        clients = {'pandoc': (client, {'pandoc_convert': schema}, info)}
        coordinator = host.Host(clients, {'job': self.src}, {}, self.dest / 'state')
        self.assertEqual(asyncio.run(coordinator.call('pandoc', 'pandoc_convert'))['text'], text.text)
        text.text = '[bad] → Error: invalid'
        with self.assertRaisesRegex(intake.Rejected, 'conversion_failed'):
            asyncio.run(coordinator.call('pandoc', 'pandoc_convert'))
