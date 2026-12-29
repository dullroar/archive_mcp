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
