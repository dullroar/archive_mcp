"""Run the offline review integration against local sibling checkouts."""
import asyncio
import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from host import Host, artifact, fleet
from intake import Rejected, digest
from review import video_thumbnail, sparse_review


def clip(*args):
    return subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *args], check=True,
                          stdout=subprocess.PIPE, timeout=30).stdout


async def main(repos):
    with tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp).resolve()
        commands, env = {}, {}
        for name in ('ffmpeg', 'vips'):
            repo = repos / (name + '_mcp')
            exe = 'Scripts/python.exe' if os.name == 'nt' else 'bin/python'
            runtime = next(repo / v / exe for v in ('.venv-astra', '.venv') if (repo / v / exe).is_file())
            commands[name] = runtime, repo / 'server.py'
            for direction in ('INPUT', 'OUTPUT'):
                env[f'{name.upper()}_MCP_{direction}_ROOT'] = str(job)
        video, rotated = job / 'video.mp4', job / 'rotated.mov'
        clip('-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=25:d=2', '-c:v', 'libx264', str(video))
        modern = b'-display_rotation' in clip('-h', 'full')
        clip(*(['-display_rotation', '-90'] if modern else []), '-i', str(video), '-c', 'copy',
             *([] if modern else ['-metadata:s:v:0', 'rotate=-90']), str(rotated))
        async with fleet(commands, env, job) as clients:
            roots = {'job': job}
            state = job / 'receipts.json'
            host = Host(clients, roots, {}, state)
            for path, dims in ((video, (320, 180)), (rotated, (180, 320))):
                source = artifact(roots, 'job', path.name, 'video/mp4', 'fixture', path.stem)
                name = path.stem + '.jpg'
                result = await video_thumbnail(host, source, name, 1.19)
                frame = result['outputs'][0]['frame']
                assert (frame['width'], frame['height']) == dims
                assert abs(frame['actual_seconds'] - 1.2) < .0001 and frame['requested_seconds'] == 1.19
                assert result['status'] == 'verified'
                host.verify()
                resumed = Host(clients, roots, {}, state)
                assert result == await video_thumbnail(resumed, source, name, 1.19)
            # Use the decoder test vector from the same checkout as the worker.
            python, server = commands['vips']
            sample = subprocess.check_output(
                [python, '-c', 'from mcp_tools.decode import HEIC; import sys; sys.stdout.buffer.write(HEIC)'],
                cwd=server.parent, timeout=30)
            (job / 'image.heic').write_bytes(sample)
            (job / '.denied.heic').write_bytes(sample)
            names = ['image.heic', 'video.jpg', 'image.heic', '.denied.heic']
            items = [dict(id=str(i), path=leaf, root='job', sha256=digest(job / leaf))
                     for i, leaf in enumerate(names)]
            # PNG from VIPS thumbnail of this exact synthetic HEIC on a decoder-enabled host.
            assert items[0]['sha256'] == '0ec4ccd078b78f3d982919e4dad583d89cb4d06353c31c95d89cf0ea2b9e936f'
            prior_file = job / 'prior.png'
            prior_file.write_bytes(base64.b64decode(
                'iVBORw0KGgoAAAANSUhEUgAAABgAAAAQCAIAAACDRijCAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAA'
                'tGVYSWZJSSoACAAAAAYAEgEDAAEAAAABAAAAGgEFAAEAAABWAAAAGwEFAAEAAABeAAAAKAEDAAEA'
                'AAACAAAAEwIDAAEAAAABAAAAaYcEAAEAAABmAAAAAAAAADhjAADoAwAAOGMAAOgDAAAGAACQBwAE'
                'AAAAMDIxMAGRBwAEAAAAAQIDAACgBwAEAAAAMDEwMAGgAwABAAAA//8AAAKgBAABAAAAGAAAAAOg'
                'BAABAAAAEAAAAAAAAACBKj1IAAAAGklEQVR4nGOQM/SnCmIYNWjUoFGDRg2iDAEAgrTtAUCMTHkA'
                'AAAASUVORK5CYII='
            ))
            prior = {sid: dict(id=sid, output=prior_file.name, status='successful',
                               sha256=digest(prior_file), source_sha256=items[0]['sha256'])
                     for sid in ('0', '2', '3')}
            report = await sparse_review(host, items, 'review', prior)
            assert [r['target_id'] for r in report['results']] == ['0', '1', '2', '3']
            first, jpeg, repeat, denied = report['results']
            assert jpeg['status'] == 'ok' and denied['status'] == 'error'
            assert 'prior_preview' not in denied and 'source_sha256' not in denied
            for row in (first, repeat):
                assert row['source_sha256'] == items[0]['sha256']
                if report['heic_decoder']['selected']:
                    assert row['status'] == 'ok'
                else:
                    assert row['reason'] == 'decoder_unavailable' and row['prior_preview'] == 'verified'
                    preview = row['preview']
                    assert preview['target_id'] == row['target_id'] and preview['provenance'] == 'prior'
                    assert (preview['width'], preview['height']) == (24, 16)
            print('HEIC decoder:', report['heic_decoder']['selected'])
            (job / name).write_bytes(b'changed')
            try:
                resumed.verify()
            except Rejected as exc:
                assert str(exc) == 'changed'
            else:
                raise AssertionError('Stale receipt accepted')
            print('Verified two oriented frames, resume, sparse review and tamper rejection')


if __name__ == '__main__':
    asyncio.run(asyncio.wait_for(main(Path(sys.argv[1]).resolve()), 150))
