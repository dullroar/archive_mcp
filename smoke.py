"""MCP-16, MCP-17, MCP-20. Real client, process restart, private synthetic roots."""
import asyncio
import hashlib
import json
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from host import Host
from test_zip import package
from test_inventories import write_tar


@asynccontextmanager
async def connect(name, repo, env, cwd, python=sys.executable):
    params = StdioServerParameters(command=str(python), args=[str(repo / 'server.py')],
                                  env={**env, 'PYTHONDONTWRITEBYTECODE': '1'}, cwd=str(cwd))
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        info = await client.initialize()
        assert info.server_info.version, "Missing implementation version"
        tools = {t.name: t for t in (await client.list_tools()).tools}
        yield client, tools, info


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        src, dest = base / 'src', base / 'dest'
        src.mkdir()
        dest.mkdir()
        env = {'ARCHIVE_INPUT_ROOTS': json.dumps({'fixture': str(src)}), 'ARCHIVE_OUTPUT_ROOT': str(dest)}
        original = package([('a', b'x'), ('a', b'y')])
        (src / 'a.zip').write_bytes(original)
        (src / 'month.html').write_text(
            '<article><h3 class="post-title"><a href="https://example.org/a">A</a></h3>'
            '<div class="post-body">One</div></article>', encoding='utf-8')
        (src / 'single.zip').write_bytes(package([('file', b'one')]))
        album_name = 'Takeout/Google Photos/Example.../metadata.json'
        (src / 'album.zip').write_bytes(package([(album_name, b'{}')]))
        write_tar(src / 'test.txz', 3)
        items = [{'id': 'first', 'root': 'fixture', 'path': 'a.zip'}]
        for attempt in range(2):
            async with connect('archive', Path(__file__).resolve().parent, env, base) as (client, tools, info):
                async def call(name, **args):
                    result = await client.call_tool(name, args)
                    assert not result.is_error, result.content
                    return result.structured_content
                assert len(tools) == 17 and 'create_zip' in tools
                album = [dict(items[0], path='album.zip')]
                if not attempt:
                    rejected = await call('list_members', items=album, mode='hash')
                    member = rejected['rows'][0]
                    assert member['status'] == 'unsafe_path' and not member['bytes_read_for_hash']
                    recovery = dict(items=album, selected=[member['id']], recover_album_periods=True)
                    preview = await call('plan_extraction', **recovery)
                    row = preview['rows'][0]
                    assert row['name'] == album_name and row['crc32_verified']
                    assert row['destination'] == 'member-' + member['id'] + '.bin'
                    recovery['token'] = preview['token']
                    assert (await call('extract', **recovery))['verified'] == 1
                else:
                    assert (await call('verify_extraction', **recovery))['verified'] == 1
                if not attempt:
                    txz = dict(items[0], path='test.txz')
                    header = await call('inspect_archive', item=txz)
                    assert header['format'] == 'tar.xz' and header['complete'], header
                    args = dict(items=[txz], limit=1, inventory_digest=header['inventory_digest'])
                    first = await call('list_members', **args)
                    second = await call('list_members', start=first['next'], **args)
                    assert second['rows'][0]['ordinal'] == 1 and not second['content_verified']
                    assert second == await call('list_members', start=first['next'], **args)
                    cached = await call('cache_extraction_plan', items=items)
                    progress = await call('run_extraction_job', items=items, plan_id=cached['plan_id'],
                                          token=cached['token'], action='progress')
                    assert progress['remaining'] == 2, progress
                    formats = await call('list_archive_formats')
                    assert '7z' in formats['write'], formats
                    args = dict(item=dict(items[0], path='single.zip'), destination='out.tar.bz2', to='tar.bz2')
                    draft = await call('convert_archive', **args)
                    converted = await call('convert_archive', **args, token=draft['token'])
                    assert converted['status'] == 'verified', converted
                    args = dict(items=[dict(items[0], member='nested/a.zip')], destination='new.zip')
                    draft = await call('create_zip', **args)
                    packed = await call('create_zip', **args, token=draft['token'])
                    assert packed['status'] == 'verified', packed
                assert (await call('list_roots'))['input_roots'] == [str(src)]
                assert (await call('capabilities'))['input_roots'] == ['fixture']
                assert (await call('inspect_archive', item=items[0]))['entries'] == 2
                assert (await call('inventory', root='fixture'))['rows'][0]['size'] == len(original)
                assert (await call('inspect_manifest', items=items))['rows'][0]['status'] == 'ok'
                host = Host({'archive': (client, tools, info)}, {'fixture': src}, {}, dest / 'state.json')
                expected = dict(items[0], expected_size=len(original),
                                expected_sha256=hashlib.sha256(original).hexdigest())
                verified = await host.call('archive', 'verify_files', items=[expected, dict(expected, id='second')])
                assert [r['status'] for r in verified['rows']] == ['match', 'match']
                page = dict(items[0], path='month.html')
                index = await call('index_blogger_page', item=page)
                anchor = {k: index['rows'][0][k] for k in ('permalink', 'body_fingerprint', 'media_fingerprint')}
                check = await host.call('archive', 'index_blogger_page', item=page, anchors=[dict(anchor, id='post')])
                assert check['comparisons'][0]['status'] == 'match'
                assert (await call('list_members', items=items, limit=1))['next'] == 1
                assert (await call('compare_archives', items=items, loose=[]))['total'] == 0
                if attempt == 0:
                    plan = await call('plan_extraction', items=items)
                    token = plan['token']
                    assert (await call('extract', items=items, token='0' * 64))['error'] == 'plan_changed'
                done = await call('extract', items=items, token=token, limit=1)
                assert done['remaining'] == 1 - attempt, done
                if attempt:
                    assert (await call('verify_extraction', items=items, token=token))['verified'] == 2
        assert original == (src / 'a.zip').read_bytes()
        print('17 archive tools, restart and readback passed')


if __name__ == '__main__':
    asyncio.run(asyncio.wait_for(main(), 60))
