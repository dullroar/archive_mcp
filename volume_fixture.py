"""MCP-22 synthetic volume accounting, repeated content and Windows peak working set."""
import asyncio
import ctypes
import sys
import tempfile
import time
from pathlib import Path

import pyvips
from host import Host, fleet
from visual import previews


def peak():
    # Windows PROCESS_MEMORY_COUNTERS, fixed fields through PeakWorkingSetSize.
    data = (ctypes.c_size_t * 16)()
    ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(data), ctypes.sizeof(data))
    return data[1] if ctypes.sizeof(ctypes.c_size_t) == 8 else data[2]


async def run(repo):
    from io import BytesIO
    from PIL import Image
    import pillow_heif
    encoded = BytesIO()
    pillow_heif.from_pillow(Image.new('RGB', (24, 16), (30, 50, 80))).save(encoded, quality=85)
    heic = encoded.getvalue()
    with tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp)
        folder = job / 'input'
        folder.mkdir()
        records = []
        seeds = [bytes((pyvips.Image.black(64, 48, bands=3) + i * 20).cast('uchar').pngsave_buffer())
                 for i in range(10)]
        for i in range(5081):
            ext, data = ('png', seeds[i % 10])
            if i < 242:
                ext, data = 'heic', heic
            elif i >= 4860:
                ext, data = 'txt', b'unsupported'
            elif i == 4859:
                data = b'malformed'
            name = f'input/asset-{i}.{ext}'
            (job / name).write_bytes(data)
            records.append(dict(root='job', path=name, id=f'i{i}'))
        env = {'VIPS_MCP_INPUT_ROOT': tmp, 'VIPS_MCP_OUTPUT_ROOT': tmp, 'VIPS_MCP_HEIF_FALLBACK': 'pillow-heif'}
        async with fleet({'vips': (sys.executable, repo / 'server.py')}, env, job) as clients:
            h = Host(clients, {'job': job}, {}, job / 'state.json')
            observed = []
            call = h.call

            async def count(*args, **kwargs):
                observed.append(args[1])
                return await call(*args, **kwargs)

            h.call = count
            prior = {}
            for mode in ('cold', 'warm'):
                observed.clear()
                start = time.monotonic()
                result = await previews(h, records, prior)
                print(mode, result['totals'], 'seconds', round(time.monotonic()-start, 2),
                      'MCP calls', len(observed), 'host peak bytes', peak(), flush=True)
                assert result['totals'] == dict(attempted=5081, successful=4859, failed=1, skipped=221)
                assert len({r['id'] for r in result['rows']}) == 5081
                assert observed.count('thumbnail') == (11 if mode == 'cold' else 0)
                prior = {r['id']: r for r in result['rows']}


if __name__ == '__main__':
    asyncio.run(run(Path(sys.argv[1]).resolve()))
