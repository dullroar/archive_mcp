"""MCP-29. Synthetic host tests. Use --smoke VIPS_PYTHON VIPS_SERVER to exercise real stdio."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from intake import Rejected, digest, identity
from visual import sheets
from visual_sheets import select_sheets, verified_crop


def records(root):
    source = root / 'preview.png'
    sha = digest(source)
    return [dict(id=f'x{i}', source_sha256=sha, sha256=sha, warnings=['partial'] if i == 1 else [],
                 output=source.name, status='successful') for i in range(33)]


class Selection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        (self.root / 'preview.png').write_bytes(b'fixture')
        self.calls = []
        self.dimensions = {}
        self.host = SimpleNamespace(roots={'job': self.root}, policy='test', snapshot='one',
                                    cancelled=False, call=self.call)

    async def call(self, server, tool, **args):
        self.assertEqual(server, 'vips')
        self.calls.append((tool, args))
        if tool == 'preflight_publish':
            return dict(operation=args['operation'], extension='.png', publishable=True)
        if tool == 'verify_decode':
            width, height = self.dimensions[args['input_path']]
            return dict(mime_type='image/png', preservation_ok=True, width=width, height=height)
        name = args['output_file']
        if tool == 'create_contact_sheet':
            columns = args['columns']
            rows = (len(args['input_paths']) + columns - 1) // columns
            self.dimensions[name] = columns * 132 - 4, rows * 132 - 4
        else:
            self.assertEqual(tool, 'crop_image')
            self.dimensions[name] = args['width'], args['height']
        with (self.root / name).open('xb') as output:
            output.write(identity(args).encode())
        return {}

    async def test_selection_order_retired_cache_and_partial_row(self):
        pages = await sheets(self.host, records(self.root))
        ids = [f'x{n}' for n in reversed(range(33))]
        selected = await select_sheets(self.host, pages, ids, retired=['x31'], show_ids=True)
        self.assertEqual([len(p['tiles']) for p in selected], [32, 1])
        first, hidden, last = selected[0]['tiles'][0], selected[0]['tiles'][1], selected[1]['tiles'][0]
        self.assertEqual((first['id'], first['number'], last['id']), ('x32', 33, 'x0'))
        self.assertEqual(selected[0]['tiles'][31]['warnings'], ['partial'])
        self.assertEqual(hidden, {'tile': 1, 'redacted': True})
        crops = [args for tool, args in self.calls if tool == 'crop_image']
        self.assertEqual(len(crops), 32)
        self.assertEqual((crops[1]['left'], crops[1]['top']), (264, 924))
        outputs = [a for t, a in self.calls if t == 'create_contact_sheet' and a.get('order') == 'given']
        self.assertIsNone(outputs[0]['input_paths'][1])
        self.assertEqual(outputs[0]['tile_ids'][:3], [33, None, 31])
        self.assertFalse(list(self.root.glob('crops-*')))
        warm = await select_sheets(self.host, pages, ids, retired=['x31'], show_ids=True, previous=selected)
        self.assertTrue(all(p['reused'] for p in warm))
        (self.root / selected[0]['output']).write_bytes(b'mutation')
        with self.assertRaisesRegex(Rejected, 'cache_changed'):
            await select_sheets(self.host, pages, ids, retired=['x31'], show_ids=True, previous=selected)

    async def test_crop_rejects_wrong_slot_format_and_stale_source(self):
        page = (await sheets(self.host, records(self.root)))[-1]
        with self.assertRaisesRegex(Rejected, 'unknown_tile'):
            await verified_crop(self.host, page, 1, 'outside.png')
        with self.assertRaisesRegex(Rejected, 'sheet_format'):
            await verified_crop(self.host, page, 0, 'wrong.jpg')
        (self.root / page['output']).write_bytes(b'stale')
        with self.assertRaisesRegex(Rejected, 'cache_changed'):
            await verified_crop(self.host, page, 0, 'crop.png')
        self.assertFalse(any(tool == 'crop_image' for tool, _ in self.calls))


async def smoke(python, server):
    from fixture import tile
    from host import Host, ToolFailure, fleet
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        tile(root / 'preview.png')
        env = {'VIPS_MCP_INPUT_ROOT': str(root), 'VIPS_MCP_OUTPUT_ROOT': str(root)}
        async with fleet({'vips': (python, server)}, env, root) as clients:
            host = Host(clients, {'job': root}, {}, root / 'state.json')
            pages = await sheets(host, records(root))
            ids = [f'x{n}' for n in reversed(range(33))]
            selected = await select_sheets(host, pages, ids, retired=['x31'], show_ids=True)
            assert [len(p['tiles']) for p in selected] == [32, 1]
            assert selected[0]['tiles'][1]['redacted']
            assert selected[1]['tiles'][0]['id'] == 'x0'
            assert not list(root.glob('crops-*'))
            try:
                await host.call('vips', 'preflight_publish', operation='crop_image', output_file='bad.jpg')
            except ToolFailure as exc:
                assert exc.code == 'invalid_input'
            else:
                raise AssertionError('unexpected_format')
            print('MCP-29 real host/VIPS: 33 occurrences, one redaction, two verified PNG pages')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--smoke']:
        asyncio.run(smoke(*map(Path.absolute, map(Path, sys.argv[2:]))))
    else:
        unittest.main()
