"""MCP-09/10/11/18/19. Synthetic, offline Windows fleet integration."""
import asyncio
import json
import os
import struct
import sys
import tempfile
import wave
import zlib
from pathlib import Path

from gpx_batch import inspect_batch
from host import Host, Manifest, Step, artifact, contract, fleet
from intake import digest, identity, locate, require
from routes import compare, excluded, samples
from test_zip import package

HERE = Path(__file__).resolve().parent


def tile(path, points=(), profile=False):
    """Make a synthetic contour or profile test tile. No real terrain or basemap."""
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    width, height = 256, 160
    pixels = [bytearray() for _ in range(height)]
    for y, line in enumerate(pixels):
        for x in range(width):
            contour = (x*x + y*y) // 1200
            line.extend((230, 236, 224) if profile else (190 + contour % 5 * 8, 210, 172))
    if points:
        xy = [(i, float(p[3])) if profile else (p[1], p[0]) for i, p in enumerate(points)]
        def axis(values, size):
            low, high = min(values), max(values)
            return [round((.14 + .72 * (v - low) / (high-low or 1)) * size) for v in values]
        x, y = zip(*xy)
        coords = list(zip(axis(x, width), axis(y, height)))
        for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
            for i in range(256):
                a = round(x1 + (x2-x1)*i/255)
                b = height - round(y1 + (y2-y1)*i/255)
                for j in range(b-1, b+2):
                    pixels[j][3*a:3*a+6] = b'\xa6\x21\x14' * 2
    raw = b''.join(b'\0' + row for row in pixels)
    with path.open('xb') as stream:
        stream.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def seed(src, job):
    tile(job / 'image.png')
    with wave.open(str(job / 'sound.wav'), 'wb') as w:
        w.setparams((1, 2, 8000, 0, 'NONE', 'NONE'))
        w.writeframes(bytes(16000))
    (job / 'note.md').write_text('# Synthetic document\n', encoding='utf-8')
    def track(count, extra=''):
        points = ''.join(f'<trkpt lat="{10+i}" lon="{10+i}"><ele>{100+i*i}</ele>'
                         f'<time>2001-01-01T00:0{i}:00Z</time></trkpt>' for i in range(count))
        return (f'<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">'
                f'{extra}<trk><trkseg>{points}</trkseg></trk></gpx>').encode()
    inner = package([('same.gpx', track(3)), ('same.gpx', track(4)),
                     ('hidden.gpx', track(0, '<wpt lat="2" lon="2"/>')),
                     ('empty.gpx', track(0, '<rte/>')), ('other.txt', b'unrelated')])
    (src / 'part.zip').write_bytes(package([('nested.zip', inner), ('parallel.zip',
                                    package([('same.kml', b'<kml/>')])), ('account', b'private')]))


async def routes(host, step, refs):
    items = [{'id': 'source', 'root': 'intake', 'path': 'part.zip'}]
    request = dict(items=items, routes=True)
    selection = await host.call('archive', 'list_members', items=items, mode='routes')
    assert len(selection['rows']) == 5 and 'account' not in str(selection)
    maps = [r for r in selection['rows'] if r['name'].endswith('.kml')]
    candidates = [r for r in selection['rows'] if r['name'].endswith('.gpx')
                  and Path(r['name']).stem == Path(maps[0]['name']).stem]
    assert len(candidates) == 2  # Keep ambiguous map matches for review.
    request['selected'] = [r['id'] for r in selection['rows'] if r['name'].endswith('.gpx')]
    plan = await host.call('archive', 'plan_extraction', **request)
    request['token'] = plan['token']
    await host.call('archive', 'extract', **request)
    verified = await host.call('archive', 'verify_extraction', **request)
    assert verified['verified'] == 4
    job = host.roots['job']
    allowed = []
    count = 0
    for index, row in enumerate(plan['rows']):
        source = locate(job, plan['folder'] + '/' + row['destination'])
        require(digest(source) == row['sha256'], 'changed')
        paths = [str(source)]
        for tool in ('inspect_gpx', 'validate_gpx'):
            result = await host.call('gpx', tool, paths=paths)
            row_status = result['files'][0]
            require(row_status.get('ok') if tool == 'inspect_gpx' else row_status['status'] in ('ok', 'warnings'), 'gpx_error')
        points, waypoints = [job / f'{k}{index}.csv' for k in ('p', 'w')]
        for tool, out, args in [('export_points_csv', points, {'object_kind': 'both'}),
                                ('export_waypoints_csv', waypoints, {})]:
            result = await host.call('gpx', tool, paths=paths, output_path=str(out), **args)
            require(result['published'], 'export_error')
        lines = samples(points, waypoints)
        if excluded(lines, host.local_policy['zones']):
            count += 1
            continue
        if lines:
            allowed.append((lines, source, row))
    assert count == 1 and len(allowed) == 2
    assert compare(allowed[0][0], allowed[1][0])['match'] == 'retained_prefix'
    paths = [str(r[1]) for r in allowed]
    options = dict(paths=paths, elevation_unit='ft')
    timing = host.clients['gpx'][1]['summarize_timing'].input_schema['properties']
    assert 'elevation_unit' not in timing
    await host.call('gpx', 'summarize_timing', **{k: v for k, v in options.items() if k in timing})
    result = await host.call('gpx', 'summarize_gpx', **options)
    assert all(f['objects'][0]['start_time_utc'].startswith('2001-01-01') for f in result['files'])
    line = next(iter(allowed[0][0].values()))
    tile(job / 'a-terrain.png', line)
    tile(job / 'b-chart.png', line, True)
    for name in ('a-terrain.png', 'b-chart.png'):
        await host.call('vips', 'get_info', input_path=name)
    await host.call('vips', 'create_contact_sheet', input_paths=['a-terrain.png', 'b-chart.png'],
                    output_file='offline-route.png', columns=1, tile_width=256, tile_height=160)
    info = await host.call('vips', 'get_info', input_path='offline-route.png')
    require(info['width'] >= 256 and info['height'] >= 320, 'dimensions')
    print('MCP-09 contact sheet, MCP-10 UTC, MCP-18 retained prefix, excluded count', count)
    return [artifact(host.roots, 'job', 'offline-route.png', 'image/png', step.id, allowed[0][2]['id'])]


async def mixed(host, step, refs):
    obj, = refs
    path = obj.verify(host.roots)
    job = host.roots['job']
    result = await host.call('metadata', 'inspect_file', path=obj.path)
    require(result['filesystem']['size_bytes'] == obj.size, 'wrong_source')
    with path.open('rb') as stream:
        header = stream.read(16)
    if header.startswith(b'\x89PNG'):
        out, mime = 'thumb.png', 'image/png'
        await host.call('vips', 'get_info', input_path=obj.path)
        await host.call('vips', 'thumbnail', input_path=obj.path, output_file=out, width=64)
        info = await host.call('vips', 'get_info', input_path=out)
        require(info['width'] == 64, 'wrong_output')
    elif header.startswith(b'RIFF') and header[8:12] == b'WAVE':
        out, mime = 'audio.flac', 'audio/flac'
        await host.call('ffmpeg', 'probe', input=obj.path)
        await host.call('ffmpeg', 'convert_audio', input=obj.path, output=out)
        probe = await host.call('ffmpeg', 'probe', input=out)
        require(probe['media']['container'] == 'flac', 'wrong_output')
        batch = await host.call('ffmpeg', 'probe', input='*.wav')
        assert len(batch['results']) == 1
        if host.local_policy['candidates']:
            assert 'date_evidence' in batch['results'][0]['media']
        print('MCP-11 batch probe returned one source')
    elif header.startswith(b'# '):
        out, mime = 'page.html', 'text/html'
        require(not (job / out).exists(), 'collision')
        await host.call('pandoc', 'pandoc_convert', source=str(path), to='html5', output_file=str(job / out))
        require('Synthetic document</h1>' in (job / out).read_text(), 'wrong_output')
    else:
        raise ValueError('unsupported')
    obj.verify(host.roots)
    return [artifact(host.roots, 'job', out, mime, step.id, obj.occurrence)]


async def batch_fixture(host):
    root = host.roots['intake']
    fixture = b'<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1"><rte/></gpx>'
    items = []
    for i in range(344):
        name = f'track[{i}].gpx'
        items.append(dict(root='intake', id=str(i), path=name))
        (root / name).write_bytes(fixture if i != 203 else b'invalid')
    for count in (0, 1, 200, 201, 344):
        ledger = await inspect_batch(host, items[:count], 'job')
        assert len(ledger) == count
        assert sum(r['status'] == 'ok' for r in ledger.values()) == count - int(count > 203)
    (root / items[100]['path']).write_bytes(fixture + b' ')
    resumed = await inspect_batch(host, items, 'job', previous=ledger)
    assert resumed['100']['status'] == 'changed'
    assert resumed['203']['status'] != 'ok'
    assert len(resumed) == 344
    print('MCP-20 verified GPX 0/1/200/201/344, malformed and changed source')


async def member_dates(host):
    items = [{'id': 'photos', 'root': 'intake', 'path': 'photos.zip'}]
    rows = (await host.call('archive', 'list_members', items=items))['rows']
    selected = [rows[0]['id']]
    plan = await host.call('archive', 'plan_extraction', items=items, selected=selected)
    args = dict(items=items, selected=selected, token=plan['token'])
    await host.call('archive', 'extract', **args)
    await host.call('archive', 'verify_extraction', **args)
    path = plan['folder'] + '/' + plan['rows'][0]['destination']
    member = locate(host.roots['job'], path)
    assert digest(member) == plan['rows'][0]['sha256']
    result = await host.call('metadata', 'read_date_manifest',
                             records=[dict(source_id=selected[0], path=path)])
    assert result['results'][0]['status'] == 'ok'
    assert result['results'][0]['source_id'] == selected[0]
    assert digest(member) == plan['rows'][0]['sha256']
    print('MCP-14 selected member date handoff passed')


async def main(repos, work=None):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        job, src = base / 'job', base / 'input'
        job.mkdir()
        src.mkdir()
        seed(src, job)
        (src / 'photos.zip').write_bytes(package([('photo.png', (job / 'image.png').read_bytes()),
                                                  ('unused.txt', b'private')]))
        env = {'ARCHIVE_INPUT_ROOTS': json.dumps({'intake': str(src)}), 'ARCHIVE_OUTPUT_ROOT': str(job)}
        commands = {'archive': (sys.executable, HERE / 'server.py')}
        for name in ('metadata', 'gpx', 'ffmpeg', 'vips', 'pandoc'):
            repo = repos / (name + '_mcp')
            runtime = Path('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            python = repo / '.venv-astra' / runtime
            if not python.is_file():
                python = repo / '.venv' / runtime
            checkout = repo
            if work and name in ('metadata', 'pandoc', 'ffmpeg', 'vips'):
                checkout = work / repo.name / 'astra/worktrees/intake'
                require((checkout / 'server.py').is_file(), 'missing_candidate')
            commands[name] = python, checkout / 'server.py'
            for direction in ('INPUT', 'OUTPUT'):
                prefix = 'METADATA' if name == 'metadata' else name.upper() + '_MCP'
                env[f'{prefix}_{direction}_ROOT' + ('S' if name == 'gpx' else '')] = str(job)
        async with fleet(commands, env, job) as clients:
            roots = {'job': job, 'intake': src}
            policy = {'candidates': bool(work), 'zones': [(1, 1, 3, 3)], 'renderer': 'synthetic-v1'}
            host = Host(clients, roots, policy, job / 'receipts.json')
            handoff = await host.preflight('intake', 'job', files=['part.zip'],
                                           servers=list(commands), batches={'archive': 1, 'vips': 1})
            require('archive' not in handoff['stage_for'] and 'vips' in handoff['stage_for'], 'root_mismatch')
            if work:
                await member_dates(host)
                await batch_fixture(host)
            steps, artifacts, bindings = [], {}, {}
            for i, name in enumerate(('image.png', 'sound.wav', 'note.md', 'part.zip')):
                root = 'job' if i < 3 else 'intake'
                ref = 'input' + str(i)
                artifacts[ref] = artifact(roots, root, name, 'application/octet-stream', 'seed', ref)
                server, tool = ('metadata', 'inspect_file') if i < 3 else ('archive', 'list_members')
                version, schema = contract(clients, server, tool)
                sid = f'step{i}'
                steps.append(Step(id=sid, depends=[], server=server, tool=tool, inputs=[ref], role='derivative',
                                  version=version, schema_digest=schema))
                bindings[sid] = mixed if i < 3 else routes
            manifest = Manifest(steps=steps, artifacts=artifacts, policy_digest=identity(policy))
            plan = Manifest.model_validate_json(manifest.model_dump_json())
            await host.run(plan, bindings, dry_run=True)
            result = await host.run(plan, bindings)
            print('MCP-19', result)
            assert set(result.values()) == {'verified'}, host.status()
            host.verify()
            before = {p.name: p.stat().st_mtime_ns for p in job.iterdir() if p.suffix in ('.png','.html','.flac')}
            resumed = Host(clients, roots, policy, host.state)
            assert await resumed.run(plan, bindings) == result
            assert all((job / name).stat().st_mtime_ns == stamp for name, stamp in before.items())
            print('MCP-19 clean resume passed')


if __name__ == '__main__':
    try:
        asyncio.run(asyncio.wait_for(main(*(Path(arg).resolve() for arg in sys.argv[1:])), 180))
    except ExceptionGroup as group:
        error = group
        while isinstance(error, ExceptionGroup):
            error = error.exceptions[0]
        raise error from None
