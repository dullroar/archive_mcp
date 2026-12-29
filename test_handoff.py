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
        self.assertIn(sys.executable, str(caught.exception))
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

    async def test_underlying_error(self):
        session = NS(call_tool=AsyncMock(return_value=NS(isError=True, structuredContent={
            'code': 'invalid_input', 'message': 'private'})))
        clients = {'vips': (session, {'crop_image': NS(inputSchema={}, outputSchema=None)},
                            NS(serverInfo=NS(version='1'), protocolVersion='v'))}
        host = Host(clients, {'job': self.base}, {}, self.base / 'state')
        with self.assertRaises(ToolFailure) as caught:
            await host.call('vips', 'crop_image')
        self.assertEqual(str(caught.exception), 'vips.crop_image.invalid_input')
