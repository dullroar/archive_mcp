"""MCP-53. Measure decompression across review, interruption and verification."""
from unittest.mock import patch

import archives
import intake
import jobs
import mcp_fs_policy as fs
from test_inventory import Scratch
from test_zip import package


class Jobs(Scratch):
    def setUp(self):
        super().setUp()
        self.enterContext(fs.scope())
        self.items = [self.item('many.zip')]
        self.path = self.src / 'many.zip'
        self.path.write_bytes(package([(f'path/{i}.txt', str(i).encode()) for i in range(401)]))

    def test_page_resume(self):
        with patch.object(archives, 'consume', wraps=archives.consume) as consume:
            first = jobs.page(self.items)
            self.assertEqual(consume.call_count, 401)
            with patch.object(archives, 'visit', side_effect=AssertionError('unexpected ZIP read')):
                second = jobs.page(self.items, cursor=first['next_cursor'])
                last = jobs.page(self.items, cursor=second['next_cursor'])
            self.assertEqual([len(p['rows']) for p in [first, second, last]], [200, 200, 1])
            self.assertIsNone(last['next_cursor'])
            args = self.items, first['plan_id'], first['token']
            self.assertEqual(jobs.run(*args, batch_size=201)['remaining'], 200)
            self.assertEqual(jobs.run(*args, action='progress')['completed'], 201)
            self.assertEqual(jobs.run(*args)['verified'], 401)
            self.assertEqual(jobs.run(*args, action='verify')['verified'], 401)
            self.assertEqual(consume.call_count, 802)
            folder = self.dest / first['folder']
            self.assertEqual(len(set((folder / 'ledger.jsonl').read_bytes().splitlines())), 401)
            (folder / first['rows'][0]['destination']).write_bytes(b'X')
            for action in ('verify', 'progress', 'apply'):
                with self.assertRaisesRegex(intake.Rejected, 'modified_copy'):
                    jobs.run(*args, action=action)

    def test_stale(self):
        (self.src / 'two.zip').write_bytes(package([('another', b'a')]))
        items = self.items + [self.item('two.zip')]
        first = jobs.page(items)
        cursor = first['next_cursor']
        with self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
            jobs.page(items[::-1], cursor=cursor)
        with self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
            jobs.page(items, routes=True, cursor=cursor)
        with self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
            jobs.page(items, selected=[first['rows'][0]['id']], cursor=cursor)
        with fs.scope(include_hidden=True), self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
            jobs.page(items, cursor=cursor)
        with patch.object(jobs.time, 'time', return_value=first['expires']):
            with self.assertRaisesRegex(intake.Rejected, 'expired_plan'):
                jobs.page(items, cursor=cursor)
        cache = self.dest / ('plan-' + first['plan_id'])
        (cache / '1').write_bytes(b'[]')
        with self.assertRaisesRegex(intake.Rejected, 'cache_changed'):
            jobs.page(items, cursor=cursor)
        self.path.write_bytes(package([('new', b'x')]))
        with self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
            jobs.page(items, cursor=cursor)
        for action in ('apply', 'verify'):
            with self.assertRaisesRegex(intake.Rejected, 'stale_plan'):
                jobs.run(items, first['plan_id'], first['token'], action=action)
