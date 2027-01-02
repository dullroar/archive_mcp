"""MCP-70. Exercise the host boundary with synthetic metadata responses."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import mcp_fs_policy as fs
from host import Host, artifact
from intake import Rejected
from movie_review import legacy_hold, plan, review


class MovieReview(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.roots = {'job': self.root}
        (self.root / 'sample.MOV').write_bytes(b'original')
        (self.root / 'sample.metadata.json').write_bytes(b'record')
        self.source = artifact(self.roots, 'job', 'sample.MOV', 'video/quicktime', 'input', 'one')
        self.record = artifact(self.roots, 'job', 'sample.metadata.json', 'application/json', 'review', 'one')
        self.fields = ['width', 'capture_date']
        self.caps = dict(version=1, formats=['MOV', 'MP4'], fields=self.fields.copy(),
                         field_source_bytes=8 << 30, record_source_bytes=4 << 30,
                         header_bytes=12 << 20, boxes=4096, hydration=False,
                         timed_metadata='detect_only', in_band='not_scanned')
        common = dict(format='MOV', status='ok', source_bytes=self.source.size, source_sha256=self.source.sha256)
        scope = dict(header_bytes=6, boxes=3, issues=[], timed_metadata='not_detected', in_band='not_scanned')
        rows = {key: dict(status='present', observations=[dict(status='present', field=key, value=value)])
                for key, value in zip(self.fields, (16, 'private time'))}
        self.read = dict(common, fields=rows, movie=dict(scope, rotation_degrees=90))
        self.proof = dict(common, verified=True, movie=scope, raw_bytes=6,
                          record_bytes=self.record.size, record_sha256=self.record.sha256)
        self.data = dict(capabilities=dict(movie_metadata=self.caps),
                         list_roots=dict(input_roots=[str(self.root)], output_roots=[]),
                         read_metadata=self.read, verify_metadata_record=self.proof)
        self.calls = []
        schemas = {'capabilities': [], 'list_roots': [], 'read_metadata': ['path', 'fields'],
                   'verify_metadata_record': ['source', 'record']}
        tools = {k: SimpleNamespace(input_schema={'properties': {arg: {} for arg in args}}, output_schema={})
                 for k, args in schemas.items()}
        info = SimpleNamespace(server_info=SimpleNamespace(version='1'), protocol_version='test')
        clients = {'metadata': (self, tools, info)}
        self.host = Host(clients, self.roots, {}, self.root / 'state.json')

    async def call_tool(self, tool, args):
        self.calls.append(tool)
        self.assertNotIn('allow_hydration', args)
        if tool in ('read_metadata', 'verify_metadata_record'):
            self.assertEqual(args.get('path', args.get('source')), str(self.root / self.source.path))
        if tool == 'verify_metadata_record':
            self.assertEqual(args['record'], str(self.root / self.record.path))
        return SimpleNamespace(structured_content=self.data[tool], is_error=False)

    async def check(self, **options):
        result = await review(self.host, self.source, self.record, self.fields, **options)
        self.assertIs(result['keep_original'], True)
        self.assertNotIn('private time', json.dumps(result))
        self.assertNotIn('sample.', json.dumps(result))
        self.assertFalse(self.host.state.exists())
        return result

    async def test_headers_only_and_no_retry_on_unrelated_changes(self):
        result = await self.check()
        self.assertEqual(result['status'], 'headers_verified', result)
        self.assertEqual(result['rotation_degrees'], 90)
        self.assertEqual(result['in_band'], 'not_scanned')
        self.assertEqual(self.calls, list(self.data))
        self.calls.clear()
        self.caps['field_source_bytes'] *= 2
        self.assertEqual((await self.check(previous=result))['status'], 'skipped')
        self.assertEqual(self.calls, ['capabilities'])
        self.assertEqual((self.root / self.source.path).read_bytes(), b'original')

    async def test_selective_retry_runs_only_when_the_block_clears(self):
        self.caps['field_source_bytes'] = self.source.size - 1
        blocked = await self.check()
        self.assertEqual(blocked['reason'], 'field_source_limit')
        self.caps['record_source_bytes'] *= 2
        self.caps['fields'].append('title')
        self.assertEqual((await self.check(previous=blocked))['status'], 'hold')
        self.assertEqual(self.calls, ['capabilities'] * 2)
        self.caps['field_source_bytes'] += 1
        self.assertEqual((await self.check(previous=blocked))['status'], 'headers_verified')
        self.assertEqual(self.calls.count('verify_metadata_record'), 1)
        self.assertEqual(self.calls.count('read_metadata'), 1)
        self.caps['fields'].remove('width')
        unsupported = await self.check()
        self.assertEqual(unsupported['reason'], 'unsupported_selection')
        self.caps['fields'].append('width')
        self.assertEqual((await self.check(previous=unsupported))['status'], 'headers_verified')

    def test_legacy_queue_at_both_limits_and_changed_job(self):
        caps = self.data['capabilities']
        for old, tool in ((64 << 20, 'read_metadata'), (1 << 30, 'preserve_metadata'),
                          (1 << 30, 'verify_metadata_record')):
            with self.subTest(tool=tool):
                at = self.source.model_copy(update={'size': old, 'path': 'movie.mp4'})
                with self.assertRaisesRegex(Rejected, 'not_size_blocked'):
                    legacy_hold(at, self.fields, tool)
                above = at.model_copy(update={'size': old + 1})
                previous = legacy_hold(above, self.fields, tool)
                self.assertEqual(plan(above, self.fields, caps, previous=previous)['status'], 'ready')
                self.assertEqual(plan(above, self.fields, {})['status'], 'hold')
                for change in (dict(sha256='0' * 64), dict(occurrence='two')):
                    with self.assertRaisesRegex(Rejected, 'different_job'):
                        plan(above.model_copy(update=change), self.fields, caps, previous=previous)
        large = self.source.model_copy(update={'size': (4 << 30) + 1})
        previous = legacy_hold(large, self.fields, 'read_metadata')
        self.assertEqual(plan(large, self.fields, caps, previous=previous)['reason'], 'record_source_limit')
        with self.assertRaisesRegex(Rejected, 'movie_source'):
            plan(large.model_copy(update={'path': 'other.avi'}), self.fields, caps)

    async def test_caps_and_header_limit_fail_closed(self):
        for key, bad in (('hydration', True), ('version', True), ('fields', None), ('boxes', 0)):
            with patch.dict(self.caps, {key: bad}):
                self.assertEqual((await self.check())['status'], 'hold')
        self.assertEqual(self.calls, ['capabilities'] * 4)
        error = dict(status='error', code='limit_exceeded', reason='header_limit', error='private time')
        with patch.dict(self.data, read_metadata=error):
            result = await self.check()
        self.assertEqual(result['reason'], 'header_limit')
        self.caps['boxes'] *= 2
        self.assertEqual((await self.check(previous=result))['status'], 'skipped')
        self.caps['header_bytes'] *= 2
        self.assertEqual((await self.check(previous=result))['status'], 'headers_verified')

    async def test_partial_reads_and_timed_or_unknown_evidence_hold(self):
        for state in ('missing', 'incomplete', 'conflicting', 'unsupported'):
            with patch.dict(self.read['fields']['width'], status=state):
                result = await self.check()
                self.assertEqual(result['reason'], state + '_field')
                self.assertEqual((await self.check(previous=result))['status'], 'skipped')
        for change in (dict(issues=['unknown_box']), dict(timed_metadata='detected'),
                       dict(in_band='unknown'), dict(rotation_degrees=None)):
            with patch.dict(self.read['movie'], change):
                self.assertEqual((await self.check())['status'], 'hold')
        observed = self.read['fields']['width']['observations'][0]
        with patch.dict(self.read['fields']['width'], observations=[observed, dict(observed, value=42)]):
            self.assertEqual((await self.check())['reason'], 'conflicting_field')
        for value in ([], None, [{'status': 'missing'}]):
            with patch.dict(self.read['fields']['width'], observations=value):
                self.assertEqual((await self.check())['status'], 'hold')
        for details, reason in ((dict(timed_metadata='detected'), 'timed_metadata'),
                                (dict(issues=['unknown_box']), 'unknown_box'),
                                (dict(header_bytes=self.caps['header_bytes']+1), 'incomplete_coverage')):
            with patch.dict(self.read['movie'], details):
                self.assertEqual((await self.check())['reason'], reason)
        self.assertNotIn('verify_metadata_record', self.calls)

    async def test_source_and_record_must_match_independent_artifacts(self):
        for row in (self.read, self.proof):
            for change in (dict(source_bytes=9), dict(source_sha256='0' * 64), dict(format='MP4')):
                with patch.dict(row, change):
                    self.assertEqual((await self.check())['reason'], 'source_mismatch')
        for change in (dict(verified=False), dict(record_sha256='0' * 64), dict(record_bytes=1),
                       dict(raw_bytes=5), dict(movie=dict(self.proof['movie'], boxes=4))):
            with patch.dict(self.proof, change):
                self.assertEqual((await self.check())['reason'], 'record_mismatch')
        with patch.dict(self.data, verify_metadata_record=dict(status='error', code='readback_mismatch')):
            self.assertEqual((await self.check())['reason'], 'readback_mismatch')
        for ref in (self.source, self.record):
            path = self.root / ref.path
            before = path.read_bytes()
            path.write_bytes(b'X' * ref.size)
            self.assertEqual((await self.check())['reason'], 'changed')
            path.write_bytes(before)

    async def test_cancel_missing_and_offline_sources_never_trigger_work(self):
        with patch.object(fs, 'locate', side_effect=fs.Denied('hydration_required')):
            self.assertEqual((await self.check())['status'], 'hold')
        (self.root / self.record.path).unlink()
        self.assertEqual((await self.check())['status'], 'hold')
        self.assertNotIn('read_metadata', self.calls)
        self.host.cancel()
        self.calls.clear()
        self.assertEqual((await self.check())['reason'], 'cancelled')
        self.assertFalse(self.calls)
