"""Optional synthetic stdio smoke for seven trusted sibling checkouts."""
import asyncio
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import wave
import zipfile

from smoke import connect
import ranked_folders


def build(base, archive):
    db = sqlite3.connect(base / 'files.db')
    try:
        db.executescript("CREATE TABLE files(path TEXT); INSERT INTO files VALUES('route.kml');")
    finally:
        db.close()
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as stream:
        stream.setparams((1, 2, 8000, 0, 'NONE', ''))
        stream.writeframes(bytes(16000))
    with zipfile.ZipFile(archive, 'x') as out:
        out.writestr('route.kml', '<kml><Placemark><LineString><coordinates>3,4,10 5,6</coordinates>'
                                  '</LineString></Placemark></kml>')
        out.writestr('page.md', '# Introduction\n\nTest page')
        out.writestr('image.ppm', b'P6\n2 1\n255\n\xff\x00\x00\x00\x00\xff')
        out.writestr('audio.wav', audio.getvalue())
        out.writestr('mail.eml', b'From: test@example.org\r\nSubject: Test\r\n\r\nHi\r\n')
        out.write(base / 'files.db', 'files.db')


async def run(base, repos):
    source, unpacked, out = (base / name for name in ('src', 'unpacked', 'out'))
    for directory in (source, unpacked, out):
        directory.mkdir()
    build(base, source / 'test.zip')

    async def invoke(server, tool, **args):
        home = repos / (server + '_mcp')
        python = home / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
        env = {}
        if server == 'archive':
            home = Path(__file__).resolve().parent
            python = sys.executable
            env = {'ARCHIVE_INPUT_ROOTS': json.dumps({'sample': str(source)}),
                   'ARCHIVE_OUTPUT_ROOT': str(unpacked)}
        async with connect(server, home, env, base, python=python) as (client, tools, info):
            result = await client.call_tool(tool, args)
            assert not result.is_error, (server, tool, result.content)
            value = result.structured_content or result.content[0].text
            assert not (isinstance(value, dict) and value.get('error')), (server, tool, value)
            return value

    args = dict(item=dict(id='sample', root='sample', path='test.zip'), destination='files', to='folder')
    draft = await invoke('archive', 'convert_archive', **args)
    done = await invoke('archive', 'convert_archive', token=draft['token'], **args)
    root = Path(done['output'])
    assert root == unpacked / 'files' and done['status'] == 'verified' and done['total'] == 6
    track = await invoke('gpx', 'write_gpx', paths=[str(root / 'route.kml')], output_path=str(out / 'line.gpx'))
    assert track['verified'] and track['points'] == 2
    summary = await invoke('gpx', 'inspect_gpx', paths=[track['output_path']])
    assert summary['files'][0]['tracks'] == 1
    query = await invoke('metadata', 'query_sqlite', path=str(root / 'files.db'),
                         sql='SELECT extension(path), count(*) FROM files GROUP BY 1')
    assert query['rows'] == [['.kml', 1]]
    manifest = out / 'ranked.json'
    rank = dict(directory=str(root), destination=str(manifest), explorer=True)
    draft = await invoke('metadata', 'largest_files', **rank)
    ranked = await invoke('metadata', 'largest_files', **rank, preview=False,
                          expected_preview=draft['preview_token'])
    shortcuts = ranked_folders.preview(root, manifest, ranked['manifest_sha256'], out)
    assert len(shortcuts['links']) == 6 and all(r['target'] == str(root) for r in shortcuts['links'])
    if os.name == 'nt':
        assert ranked_folders.apply(shortcuts, shortcuts['token'])['verified'] == 6
    image = await invoke('vips', 'get_info', input_path=str(root / 'image.ppm'))
    assert (image['width'], image['height']) == (2, 1)
    media = await invoke('ffmpeg', 'probe', input=str(root / 'audio.wav'))
    assert media['ok'] and media['media']['duration_seconds'] == 1
    mail = await invoke('mbox', 'inspect_eml', path=str(root / 'mail.eml'))
    assert mail['attachments'] == []
    page = out / 'page.html'
    await invoke('pandoc', 'pandoc_convert', source=str(root / 'page.md'), source_is_file=True,
                 to='html', output_file=str(page))
    assert 'Introduction' in page.read_text(encoding='utf8')
    info = await invoke('metadata', 'inspect_file', path=str(page))
    assert info['filesystem']['status'] == 'ok'
    print('All six peers received verified paths.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(asyncio.wait_for(run(Path(tmp).resolve(), Path(sys.argv[1]).resolve()), 180))
