"""MCP-22, MCP-24. Run with the candidate vips Python in isolated scratch."""
import asyncio
import sys
import tempfile
import time
from pathlib import Path

import pyvips
from host import Host, fleet
from visual import previews, sheets
from visual_search import histogram_embedding


async def main(repo):
    with tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp)
        source = job / 'source'
        source.mkdir()
        image = pyvips.Image.black(640, 480, bands=3)
        image.pngsave(str(source / 'good.png'))
        image.jpegsave(str(source / 'other.jpg'))
        broken = source / 'broken.jpg'
        broken.write_bytes((source / 'other.jpg').read_bytes()[:-300])
        (source / 'bad.png').write_bytes(b'malformed')
        pyvips.Image.black(17000, 1).pngsave(str(source / 'oversize.png'))
        for i in range(5076):
            (source / f'unsupported{i}.txt').touch()
        files = sorted(source.iterdir(), reverse=True)
        assert len(files) == 5081
        records = [dict(id=f'row-{i}', root='job', path=f'source/{p.name}') for i, p in enumerate(files)]
        env = {'VIPS_MCP_INPUT_ROOT': tmp, 'VIPS_MCP_OUTPUT_ROOT': tmp}
        commands = {'vips': (sys.executable, repo / 'server.py')}
        async with fleet(commands, env, job) as clients:
            host = Host(clients, {'job': job}, {}, job / 'state.json')
            # MCP-09 independent basename pairs have an explicit source mapping.
            outputs = {}
            for i in range(2):
                overlay = f'legend-{1-i}.png'
                (pyvips.Image.black(8, 8, bands=4) + [255, 50, 10, 128]).cast('uchar').pngsave(str(job / overlay))
                base = ('source/good.png', 'source/other.jpg')[i]
                out = f'pair{i}.png'
                await host.call('vips', 'compose_overlay', input_path=base, overlay_path=overlay,
                                output_file=out, inset=1)
                info = await host.call('vips', 'get_info', input_path=out)
                assert (info['width'], info['height']) == (640, 480)
                outputs[(base, overlay)] = out
            assert len(set(outputs.values())) == 2
            host.cancel()
            assert (await previews(host, records[:3]))['totals']['skipped'] == 3
            host = Host(clients, {'job': job}, {}, job / 'state.json')
            t = time.monotonic()
            cold = await previews(host, records, recover=True)
            elapsed = time.monotonic() - t
            print('MCP-22 cold', cold['totals'], round(elapsed, 2), flush=True)
            assert cold['totals'] == dict(attempted=5081, successful=3, failed=2, skipped=5076)
            previous = {r['id']: r for r in cold['rows']}
            t = time.monotonic()
            warm = await previews(host, records, previous, recover=True)
            print('MCP-22 warm', warm['totals'], round(time.monotonic()-t, 2), flush=True)
            assert sum(bool(r.get('reused')) for r in warm['rows']) == 3
            pages = await sheets(host, warm['rows'])
            assert len(pages[0]['tiles']) == 3
            assert any('PARTIAL_PREVIEW_ONLY' in t['warnings'] for t in pages[0]['tiles'])
            selected = [r for r in warm['rows'] if r['status'] == 'successful']
            embedding = await histogram_embedding(host, selected[0])
            assert sum(embedding['values']) > 0
            (job / selected[0]['output']).write_bytes(b'changed')
            again = await previews(host, records, previous, recover=True)
            assert next(r for r in again['rows'] if r['id'] == selected[0]['id'])['reason'] == 'cache_changed'
            print('MCP-24 warning lineage and cache mutation verified')


if __name__ == '__main__':
    asyncio.run(main(Path(sys.argv[1]).resolve()))
