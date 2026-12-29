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
        self.src = Path(temp.name) / 'src'
        self.dest = Path(temp.name) / 'out'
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
