"""Local MCP-22/24 thumbnails and immutable source-to-tile evidence."""
from intake import digest, error, identity, locate, require
from collections import Counter


def totals(rows):
    counts = Counter(row['status'] for row in rows)
    require(len(rows) == counts['successful'] + counts['failed'] + counts['skipped'], 'unaccounted')
    return {'attempted': len(rows), **counts}


async def previews(host, records, previous=None, recover=False):
    """One bounded image per call. Each configured root has a dedicated client.

    Bind the vips input and output roots to the same private job workspace.
    Names remain local. Returned rows carry IDs and derivative paths only.
    """
    require(len(records) <= 10000 and len({r['id'] for r in records}) == len(records), 'selection')
    root = host.roots['job']
    caps = await host.call('vips', 'capabilities')
    rows = []
    shared = {}
    for index, record in enumerate(records):
        sid = record['id']
        row = {'id': sid, 'warnings': [], 'status': 'skipped'}
        rows.append(row)
        if host.cancelled:
            row['reason'] = 'cancelled'
            continue
        try:
            require(record['root'] == 'job', 'unknown_root')
            name = record['path']
            source = locate(root, name)
            require(source.is_file(), 'not_file')
            if source.stat().st_size > caps['limits']['file_bytes']:
                row['reason'] = 'oversize'
                continue
            if source.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.tif', '.tiff', '.heic'}:
                row['reason'] = 'unsupported'
                continue
            if any(c in name for c in '*?[]'):
                row['reason'] = 'unsupported_literal'
                continue
            sha = digest(source)
            key = identity([sha, 'thumbnail-v1', caps, host.policy, host.snapshot, recover])
            row.update(source_sha256=sha, revision=key)
            dest = f'preview-{index:05}-{key[:20]}.png'
            if key in shared:
                original = shared[key]
                # Preserve order with separate derivative names. Only the tiny
                # validated PNG is shared, never create a link to a master.
                if original['status'] != 'successful':
                    row.update(original, id=sid)
                    continue
                import shutil
                if previous and previous.get(sid, {}).get('output') == dest:
                    require(digest(locate(root, dest)) == original['sha256'], 'cache_changed')
                else:
                    src = locate(root, original['output'])
                    with src.open('rb') as preview, (root / dest).open('xb') as target:
                        shutil.copyfileobj(preview, target)
                    require(digest(locate(root, dest)) == original['sha256'], 'copy_changed')
                row.update(original, id=sid, output=dest, reused=True)
                continue
            previous_row = (previous or {}).get(sid, {})
            if (previous_row.get('revision') == key and previous_row.get('output') == dest
                    and previous_row.get('status') == 'successful'):
                require(digest(locate(root, dest)) == previous_row['sha256'], 'cache_changed')
                row.update(previous_row, reused=True)
                shared[key] = row
                continue
            facts = await host.call('vips', 'verify_decode', input_path=name)
            row.update(warnings=list(facts['warnings']), width=facts['width'], height=facts['height'])
            if facts['preservation_ok']:
                await host.call('vips', 'thumbnail', input_path=name, output_file=dest, width=128)
            elif recover and facts.get('truncated') and facts.get('mime_type') == 'image/jpeg':
                result = await host.call('vips', 'recover_preview', input_path=name, output_file=dest,
                                         width=128, acknowledge_partial=True)
                row['warnings'].extend(result['warnings'])
            else:
                row.update(status='failed', reason='decode_review')
                continue
            result = await host.call('vips', 'verify_decode', input_path=dest)
            require(result['preservation_ok'] and result['width'] <= 128, 'preview_verification')
            require(digest(source) == sha, 'changed')
            row.update(status='successful', output=dest, sha256=digest(locate(root, dest)))
            shared[key] = row
        except (OSError, ValueError, TimeoutError) as exc:
            row.update(status='failed', reason=error(exc))
    return {'rows': rows, 'totals': totals(rows)}


async def sheets(host, rows):
    """Bounded 128px previews in manifest order. Persist the ID map beside each sheet."""
    selected = [row for row in rows if row['status'] == 'successful']
    pages = []
    root = host.roots['job']
    for start in range(0, len(selected), 32):
        group = selected[start:start + 32]
        paths = [r['output'] for r in group]
        require(paths == sorted(paths), 'unexpected_order')
        for row in group:
            require(digest(locate(root, row['output'])) == row['sha256'], 'changed')
        tiles = [{'tile': i, 'id': r['id'], 'source_sha256': r['source_sha256'],
                  'warnings': r['warnings']} for i, r in enumerate(group)]
        name = 'sheet-' + identity(tiles)[:24] + '.png'
        await host.call('vips', 'create_contact_sheet', input_paths=paths, output_file=name,
                        columns=min(4, len(group)), tile_width=128, tile_height=128)
        info = await host.call('vips', 'verify_decode', input_path=name)
        require(info['preservation_ok'], 'bad_sheet')
        pages.append({'output': name, 'sha256': digest(locate(root, name)), 'tiles': tiles})
    return pages
