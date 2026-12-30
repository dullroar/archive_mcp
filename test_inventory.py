"""MCP-02, MCP-04, MCP-06, MCP-20 acceptance fixtures."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import intake


class Scratch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src = Path(temp.name).resolve() / 'src'
        self.dest = Path(temp.name).resolve() / 'out'
        self.src.mkdir()
        self.dest.mkdir()
        env = patch.dict(os.environ, ARCHIVE_INPUT_ROOTS=json.dumps({'test': str(self.src)}),
                         ARCHIVE_OUTPUT_ROOT=str(self.dest))
        env.start()
        self.addCleanup(env.stop)

    def item(self, name):
        return dict(id=name, root='test', path=name)


class Inventory(Scratch):
    def test_mcp_04_deep_denied_resume(self):
        folder = self.src / 'a/b/c/d/e'
        folder.mkdir(parents=True)
        for name in ('a', 'b', 'c'):
            (folder / name).touch()
        original = intake.plain

        def denied(path):
            if path == folder / 'b':
                raise PermissionError()
            return original(path)

        with patch.object(intake, 'plain', denied):
            first = intake.walk('test', '', limit=1)
            last = intake.walk('test', '', first['next'])
        self.assertEqual([i['status'] for i in last['rows']], ['permission_denied', 'ok'])
        self.assertIsNone(last['next'])

    def test_mcp_02_20(self):
        items = [self.item(f'[{i}]') for i in range(344)]
        for item in items[:-1]:
            (self.src / item['path']).touch()
        for n in (0, 1, 200, 201, 344):
            rows, start = [], 0
            while start is not None:
                page = intake.manifest(items[:n], start)
                rows.extend(page['rows'])
                start = page['next']
            self.assertEqual([r['id'] for r in rows], [r['id'] for r in items[:n]])
        self.assertEqual(rows[-1]['status'], 'missing')
        (self.src / '[0]').write_bytes(b'changed')
        changed = intake.manifest(items, previous={'[0]': rows[0]['revision']})
        self.assertEqual(changed['rows'][0]['status'], 'changed')
        self.assertEqual(intake.manifest([self.item('../no')])['rows'][0]['status'], 'unsafe_path')
        self.dest.rmdir()
        with self.assertRaises(FileNotFoundError):
            intake.output()


class DynamicRoots(Scratch):
    def test_dynamic_inventory_and_bound_extraction(self):
        import mcp_fs_policy as fs
        import extraction
        from test_zip import package
        (self.src / 'item.zip').write_bytes(package([('data', b'contents')]))
        (self.src / '.hidden').touch()
        (self.src / '.env').touch()
        items = [dict(id='one', path='item.zip')]
        with patch.dict(os.environ):
            for key in ('ARCHIVE_OUTPUT_ROOT', 'ARCHIVE_INPUT_ROOTS'):
                del os.environ[key]
            with fs.scope(input_root=str(self.src), output_root=str(self.dest)):
                self.assertEqual([r['path'] for r in intake.walk('default', '')['rows']], ['item.zip'])
                plan = extraction.build(items)
                self.assertEqual(extraction.apply(items, plan['token'])['verified'], 1)
            with fs.scope(input_root=str(self.src), output_root=str(self.src), include_hidden=True):
                self.assertEqual(len(intake.walk('default', '')['rows']), 2)
                with self.assertRaisesRegex(intake.Rejected, 'plan_changed'):
                    extraction.apply(items, plan['token'])
            rows = intake.walk('default', str(self.src))['rows']
            self.assertEqual(intake.source(rows[0]), self.src / 'item.zip')


class ReviewManifest(Scratch):
    def expected(self, name, data=b'abc', **kwargs):
        import hashlib
        return {**self.item(name), 'expected_size': len(data),
                'expected_sha256': hashlib.sha256(data).hexdigest(), **kwargs}

    def test_shared_source_and_independent_expectations(self):
        import copy
        for name in ('abc', 'replaced'):
            (self.src / name).write_bytes(b'abc')
        changed = self.src / 'replaced'
        stamp = changed.stat().st_mtime_ns
        changed.write_bytes(b'abd')
        os.utime(changed, ns=(stamp, stamp))
        (self.src / 'empty').touch()
        items = [self.expected('abc', id='a'), self.expected('replaced'),
                 self.expected('abc', id='b'), self.expected('empty', b''),
                 self.expected('absent'), self.expected('abc', b'abd', id='c'),
                 self.expected('abc', b'ab', id='d')]
        saved = copy.deepcopy(items)
        with patch.object(intake, 'digest', wraps=intake.digest) as digest:
            rows = intake.verify_files(items)['rows']
        self.assertEqual([r['id'] for r in rows], [i['id'] for i in items])
        self.assertEqual([r['status'] for r in rows], ['match', 'digest_mismatch', 'match',
                         'match', 'missing', 'digest_mismatch', 'size_mismatch'])
        self.assertEqual([c.args[0].name for c in digest.call_args_list], ['abc', 'replaced', 'empty'])
        self.assertEqual(items, saved)

    def test_refusals_no_open_and_read_failures(self):
        import mcp_fs_policy as fs
        names = ['private', 'cloud', 'changing', 'bad', 'good']
        for name in names:
            (self.src / name).write_bytes(b'abc')
        check, real_open = fs.check, Path.open
        opened = []

        def policy(path, **kwargs):
            if path.name in ('private', 'cloud'):
                raise fs.Denied('hydration_required' if path.name == 'cloud' else 'protected_path')
            return check(path, **kwargs)

        def record(path, *args, **kwargs):
            if path.parent == self.src:
                opened.append(path.name)
                if path.name == 'bad':
                    raise OSError('private detail')
                if path.name == 'changing':
                    with real_open(path, 'ab') as handle:
                        handle.write(b'd')
            return real_open(path, *args, **kwargs)

        with fs.scope(), patch.object(fs, 'check', policy), patch.object(Path, 'open', record):
            rows = intake.verify_files([self.expected(n) for n in names])['rows']
        self.assertEqual(opened, ['changing', 'bad', 'good'])
        self.assertEqual([r['status'] for r in rows], ['denied', 'online_only', 'changed_during_read',
                                                       'read_error', 'match'])
        self.assertNotIn('private detail', str(rows))

    def test_resume_rechecks_root_policy_and_bytes(self):
        (self.src / 'x').write_bytes(b'abc')
        items = [self.expected('x'), self.expected('x', root='unknown', id='y'),
                 self.expected(str(self.src / 'x')), self.expected('../x'), self.expected('x', id='z')]
        first = intake.verify_files(items, limit=2)
        self.assertEqual(first['next'], 2)
        self.assertEqual([r['status'] for r in first['rows']], ['match', 'denied'])
        (self.src / 'x').write_bytes(b'abd')
        last = intake.verify_files(items, start=first['next'])
        self.assertEqual(last['manifest'], first['manifest'])
        self.assertIsNone(last['next'])
        self.assertEqual([r['status'] for r in last['rows']], ['denied', 'denied', 'digest_mismatch'])
        with self.assertRaisesRegex(intake.Rejected, 'duplicate_id'):
            intake.verify_files(items * 2)
