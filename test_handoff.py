"""MCP-27, MCP-28 and error propagation for MCP-29."""
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from host import Host, ToolFailure, fleet
from intake import Rejected
from transport import environment, StartupError


class Handoff(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    async def test_isolation_restart_and_exit(self):
        inherited = dict(os.environ, PYTHONHOME='bad', UV_INTERNAL__PYTHONHOME='bad',
                         API_TOKEN='private', METADATA_INPUT_ROOT=str(self.base))
        for key in ('PYTHONHOME', 'UV_INTERNAL__PYTHONHOME', 'API_TOKEN', 'METADATA_INPUT_ROOT'):
            self.assertNotIn(key, environment('archive', inherited))
        with self.assertRaisesRegex(ValueError, 'unsafe_environment'):
            environment('archive', inherited, {'PYTHONPATH': 'bad'})
        args = {'archive': (sys.executable, Path(__file__).with_name('server.py').resolve())}
        for _ in range(2):
            async with fleet(args, inherited, self.base, per_server={'archive': {
                    'ARCHIVE_INPUT_ROOTS': '{"sample":' + json.dumps(str(self.base)) + '}'}}) as clients:
                value = await Host(clients, {'job': self.base}, {}, self.base / 'state').call('archive', 'list_roots')
                self.assertEqual(value['input_roots'], [str(self.base)])
        failure = self.base / 'exit.py'
        failure.write_text("import sys; print('private', file=sys.stderr); sys.exit(19)")
        with self.assertRaises(StartupError) as caught:
            async with fleet({'metadata': (sys.executable, failure)}, inherited, self.base):
                self.fail()
        self.assertEqual(caught.exception.exit_code, 19)
        self.assertIn('metadata', str(caught.exception))
        self.assertEqual(caught.exception.interpreter, sys.executable)
        self.assertNotIn(sys.executable, str(caught.exception))
        self.assertNotIn('private', str(caught.exception))

    async def test_handoff(self):
        roots = {k: self.base / k for k in ['a', 'b', 'c', 'd']}
        for root in roots.values():
            root.mkdir()
            (root / 'one').write_bytes(b'ab')
        h = Host({}, roots, {}, self.base / 'r')
        for source, dest in [('a', 'b'), ('c', 'd')]:
            async def call(server, tool):
                if tool == 'capabilities':
                    return dict(limits=dict(files=32))
                return dict(input_roots=[str(roots[dest])], output_roots=[str(roots[dest])])
            h.call = call
            async def check(name='one', derivative=dest, count=32):
                return await h.preflight(source, derivative, files=[name], reserve=3,
                                         servers=['vips'], batches={'vips': count})
            result = await check()
            self.assertEqual(result['stage_for'], ['vips'])
            self.assertEqual(result['required_bytes'], 5)
            self.assertEqual([p.name for p in roots[dest].iterdir()], ['one'])
            for kwargs, msg in [({'name': '../one'}, 'unsafe_path'), ({'name': 'none'}, 'missing_source'),
                                ({'derivative': source}, 'overlap'), ({'count': 33}, 'batch_limit'),
                                ({'derivative': 'unknown'}, 'unknown_root')]:
                with self.assertRaisesRegex(Rejected, msg):
                    await check(**kwargs)
            with patch('host.shutil.disk_usage', return_value=NS(free=4)), self.assertRaisesRegex(Rejected, 'disk_full'):
                await check()
            staged = await h.stage(source, dest, files=['one'], servers=['vips'])
            copy = roots[dest] / staged['staged']['one']['path']
            self.assertEqual(copy.read_bytes(), b'ab')
            self.assertEqual(staged['bindings']['vips']['input_root'], str(roots[dest]))
            copy.write_bytes(b'xx')
            with self.assertRaisesRegex(Rejected, 'stale_stage'):
                await h.stage(source, dest, files=['one'], servers=['vips'])
            h.call = AsyncMock(return_value=dict(input_roots=[], output_roots=[str(roots[dest])]))
            with self.assertRaisesRegex(Rejected, 'staging_denied'):
                await check()

    async def test_mail_grants_and_retry_policy(self):
        from host import READS, contract
        src, dst = self.base / 'source', self.base / 'derivatives'
        src.mkdir()
        dst.mkdir()
        (src / 'mail.mbox').write_bytes(b'')
        common = dict(MBOX_MCP_INPUT_ROOTS=str(src), MBOX_MCP_OUTPUT_ROOTS=str(dst),
                      GPX_MCP_INPUT_ROOTS='other', MBOX_MCP_TOKEN='private')
        child = environment('mbox', common)
        self.assertEqual(child['MBOX_MCP_INPUT_ROOTS'], str(src))
        self.assertEqual(child['MBOX_MCP_OUTPUT_ROOTS'], str(dst))
        self.assertNotIn('GPX_MCP_INPUT_ROOTS', child)
        self.assertNotIn('MBOX_MCP_TOKEN', child)
        self.assertNotIn('MBOX_MCP_INPUT_ROOTS', environment('gpx', common))
        self.assertIn('inspect_mbox', READS)
        for tool in ('export_metadata_csv', 'export_eml'):
            self.assertNotIn(tool, READS)
            self.assertEqual(contract({}, 'mbox', tool), ('absent', 'absent'))
        with self.assertRaisesRegex(Rejected, 'unapproved_tool'):
            contract({}, 'mbox', 'send_mail')
        host = Host({}, {'source': src, 'job': dst}, {}, self.base / 'state')
        async def call(server, tool):
            self.assertEqual(server, 'mbox')
            if tool == 'capabilities':
                return {'inputs': 1}
            self.assertEqual(tool, 'list_roots')
            return dict(input_roots=[str(src)], output_roots=[str(dst)])
        host.call = call
        async def check(n):
            return await host.preflight('source', 'job', files=['mail.mbox'],
                                        servers=['mbox'], batches={'mbox': n})
        report = await check(1)
        self.assertEqual(report['bindings']['mbox'], dict(input_root=str(src), output_root=str(dst)))
        with self.assertRaisesRegex(Rejected, 'batch_limit'):
            await check(2)

    async def test_underlying_error(self):
        session = NS(call_tool=AsyncMock(return_value=NS(is_error=True, structured_content={
            'code': 'invalid_input', 'message': 'private'})))
        clients = {'vips': (session, {'crop_image': NS(input_schema={}, output_schema=None)},
                            NS(server_info=NS(version='1'), protocol_version='v'))}
        host = Host(clients, {'job': self.base}, {}, self.base / 'state')
        with self.assertRaises(ToolFailure) as caught:
            await host.call('vips', 'crop_image')
        self.assertEqual(str(caught.exception), 'vips.crop_image.invalid_input')

    async def test_launch_report(self):
        from host import _revision

        entry = Path(__file__).with_name('server.py').resolve()
        args = {'archive': (sys.executable, entry)}
        revision = _revision(entry, self.base)
        async with fleet(args, {}, self.base, client_tools={'archive': ['capabilities']}) as clients:
            host = Host(clients, {}, {}, self.base / 'state')
            report = host.diagnostics['archive']
            self.assertEqual(report['revision'], revision['revision'])
            self.assertRegex(report['entry_sha256'], '^[0-9a-f]{64}$')
            self.assertRegex(report['contract_fingerprint'], '^[0-9a-f]{64}$')
            self.assertIn('list_roots', report['client_missing'])
            self.assertEqual(report['client_discovery'], 'mismatch')
            self.assertNotIn('list_roots', report['server_missing'])
            self.assertNotIn(str(entry.parent), json.dumps(report))
            self.assertNotIn(str(self.base), json.dumps(report))
        with self.assertRaisesRegex(Rejected, 'server_revision_mismatch'):
            async with fleet(args, {}, self.base, pins={'archive': '0' * 40}):
                self.fail()

    async def test_discovery_pages_and_private_diagnostics(self):
        from host import _diagnostics, _tools

        desc = NS(name='preflight_publish', input_schema={'private': str(self.base)}, output_schema=None)
        other = NS(name='get_info', input_schema={}, output_schema=None)
        info = NS(protocol_version='protocol', server_info=NS(version='private'))
        pages = [NS(tools=[other], next_cursor='next'), NS(tools=[desc], next_cursor=None)]
        tools = await _tools(NS(list_tools=AsyncMock(side_effect=pages)))
        report = _diagnostics('vips', tools, info, {}, ['get_info'])
        self.assertEqual(report['client_missing'], ['preflight_publish'])
        self.assertIn('list_roots', report['server_missing'])
        self.assertNotIn('private', str(report))
        self.assertNotIn(str(self.base), str(report))
        fresh = _diagnostics('vips', dict(reversed(tools.items())), info, {}, list(tools))
        self.assertEqual(fresh['client_discovery'], 'current')
        self.assertEqual(fresh['contract_fingerprint'], report['contract_fingerprint'])
        desc.input_schema = {}
        changed = _diagnostics('vips', tools, info, {}, None)
        self.assertEqual(changed['client_discovery'], 'unknown')
        self.assertNotEqual(changed['contract_fingerprint'], report['contract_fingerprint'])
        with self.assertRaisesRegex(Rejected, 'invalid_discovery'):
            await _tools(NS(list_tools=AsyncMock(return_value=pages[0])))
