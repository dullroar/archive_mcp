"""MCP-29. Select occurrences from verified visual.sheets pages in a private job root."""
import tempfile
from pathlib import Path

import mcp_fs_policy as fs
from intake import MAX_INPUTS, component, digest, identity, locate, require

TILE = 128
GAP = 4
LIMIT = 32


async def _vips(host, tool, **args):
    require(not host.cancelled, 'cancelled')
    root = str(host.roots['job'])
    return await host.call('vips', tool, input_root=root, output_root=root, **args)


def _digest(host, name):
    root = host.roots['job']
    for part in name.split('/'):
        component(part)
    fs.check(root / name)
    return digest(locate(root, name))


def _grid(page):
    count = len(page['tiles'])
    require(0 < count <= LIMIT, 'sheet_size')
    columns = min(4, count)
    rows = (count + columns - 1) // columns
    return columns, columns * (TILE + GAP) - GAP, rows * (TILE + GAP) - GAP


def _check(host, page):
    require(not host.cancelled, 'cancelled')
    require(page['output'].lower().endswith('.png'), 'sheet_format')
    require(_digest(host, page['output']) == page['sha256'], 'cache_changed')


async def _verify(host, name, width, height):
    info = await _vips(host, 'verify_decode', input_path=name)
    require(info['preservation_ok'] and info['mime_type'] == 'image/png'
            and (info['width'], info['height']) == (width, height), 'sheet_verification')
    return _digest(host, name)


async def _preflight(host, operation, output):
    for part in output.split('/'):
        component(part)
    require(output.lower().endswith('.png'), 'sheet_format')
    result = await _vips(host, 'preflight_publish', output_file=output, operation=operation)
    require(result['publishable'] and result['operation'] == operation
            and result['extension'] == '.png', 'publish_denied')


async def verified_crop(host, page, tile, output):
    """Bind a zero-based slot to an exact PNG crop, then verify source and derivative."""
    columns, width, height = _grid(page)
    require(type(tile) is int and 0 <= tile < len(page['tiles']), 'unknown_tile')
    row = page['tiles'][tile]
    require(row['tile'] == tile and not row.get('redacted'), 'unknown_tile')
    _check(host, page)
    await _preflight(host, 'crop_image', output)
    require(await _verify(host, page['output'], width, height) == page['sha256'], 'changed')
    y, x = divmod(tile, columns)
    await _vips(host, 'crop_image', input_path=page['output'], output_file=output,
                    left=x * (TILE + GAP), top=y * (TILE + GAP), width=TILE, height=TILE)
    sha = await _verify(host, output, TILE, TILE)
    _check(host, page)
    return {'id': row['id'], 'output': output, 'sha256': sha, 'source_sha256': row['source_sha256'],
            'warnings': list(row['warnings']), 'sheet_sha256': page['sha256'], 'tile': tile}


def _index(pages):
    index = {}
    position = 0
    for page in pages:
        _grid(page)
        for slot, row in enumerate(page['tiles']):
            position += 1
            require(row['tile'] == slot and position <= MAX_INPUTS, 'sheet_map')
            if row.get('redacted'):
                continue
            key = row['id']
            require(key not in index, 'duplicate_id')
            index[key] = page, row, row.get('number', position)
    return index


async def select_sheets(host, pages, selection, *, retired=(), show_ids=False, previous=None):
    """Keep requested ID order. Black slots replace retired occurrences without cropping them.

    Use original visual.sheets pages with stable occurrence IDs. Pass earlier output
    pages as previous to reuse verified results in the same workspace.
    """
    index = _index(pages)
    require(len(selection) <= MAX_INPUTS and len(set(selection)) == len(selection)
            and set(selection) <= index.keys(), 'selection')
    retired = set(retired)
    cache = {item['revision']: item for item in previous or []}
    result = []
    root = host.roots['job']
    for start in range(0, len(selection), LIMIT):
        keys = selection[start:start + LIMIT]
        tiles = []
        for slot, key in enumerate(keys):
            if key in retired:
                tiles.append({'tile': slot, 'redacted': True})
                continue
            source, row, number = index[key]
            _check(host, source)
            tiles.append({'tile': slot, 'id': key, 'number': number, 'source_sha256': row['source_sha256'],
                          'warnings': list(row['warnings']), 'sheet_sha256': source['sha256'],
                          'source_tile': row['tile']})
        revision = identity(['selection-v1', host.policy, host.snapshot, start, tiles, show_ids])
        output = 'selection-' + revision[:32] + '.png'
        page = dict(output=output, tiles=tiles, revision=revision)
        columns, width, height = _grid(page)
        if revision in cache:
            old = cache[revision]
            require(old['tiles'] == tiles and old['output'] == output, 'cache_changed')
            _check(host, old)
            require(await _verify(host, output, width, height) == old['sha256'], 'cache_changed')
            result.append(dict(page, sha256=old['sha256'], reused=True))
            continue
        await _preflight(host, 'create_contact_sheet', output)
        fs.check(root, output=True)
        with tempfile.TemporaryDirectory(dir=root, prefix='crops-') as tmp:
            paths = []
            for slot, key in enumerate(keys):
                if key in retired:
                    paths.append(None)
                    continue
                source, row, _ = index[key]
                name = f'{Path(tmp).name}/crop-{slot:02}.png'
                await verified_crop(host, source, row['tile'], name)
                paths.append(name)
            require(not host.cancelled, 'cancelled')
            labels = {'tile_ids': [row.get('number') for row in tiles]} if show_ids else {}
            await _vips(host, 'create_contact_sheet', input_paths=paths, order='given',
                            output_file=output, columns=columns, tile_width=TILE, tile_height=TILE,
                            spacing=GAP, **labels)
            sha = await _verify(host, output, width, height)
            for key in keys:
                if key not in retired:
                    _check(host, index[key][0])
            result.append(dict(page, sha256=sha))
    return result
