"""MCP-20. Chunk local selected GPX inputs without interpreting names as globs."""
import shutil
import tempfile
from pathlib import Path

from intake import digest, error, identity, locate, require


async def inspect_batch(host, items, scratch_root, previous=None):
    """Use a private GPX-authorized directory. Never pass submitted names as patterns."""
    require(len(items) <= 10000 and len({i['id'] for i in items}) == len(items), 'selection')
    root = host.roots[scratch_root]
    prop = host.clients['gpx'][1]['inspect_gpx'].input_schema['properties']['paths']
    cap = min(200, prop['maxItems'])
    ledger = {}
    for start in range(0, len(items), cap):
        with tempfile.TemporaryDirectory(dir=root) as stage:
            # Use a fresh, literal, job-owned name per occurrence. GPX deduplicates paths.
            pending = {}
            total = 0

            async def flush():
                if not pending:
                    return
                try:
                    result = await host.call('gpx', 'inspect_gpx', paths=list(pending))
                    require(result['schema'] == 'gpx_mcp.v1', 'schema_mismatch')
                    by_path = {r['file']: r for r in result['files']}
                    require(set(by_path) <= pending.keys() and len(by_path) == len(result['files']),
                            'unexpected_result')
                except (ValueError, OSError, TimeoutError):
                    by_path = {}
                for path, row in pending.items():
                    report = by_path.get(path)
                    if report is None:
                        row['status'] = 'incomplete'
                    elif report.get('ok'):
                        row.update(status='ok', points=report['points'])
                    else:
                        row['status'] = report['error']['code']
                    (root / path).unlink()
                pending.clear()

            for n, item in enumerate(items[start:start + cap]):
                row = ledger[item['id']] = {'id': item['id']}
                try:
                    require(item['root'] in host.roots, 'unknown_root')
                    src = locate(host.roots[item['root']], item['path'])
                    size = src.stat().st_size
                    require(size <= 25 * 1024**2, 'file_limit')
                    sha = digest(src)
                    key = identity([item, sha, host.policy, host.snapshot])
                    row.update(revision=key)
                    old = (previous or {}).get(item['id'], {})
                    if old.get('revision') == key and old.get('status') == 'ok':
                        row.update(old)
                        continue
                    if old.get('revision') and old['revision'] != key:
                        row.update(status='changed')
                        continue
                    if total + size > 200 * 1024**2:
                        await flush()
                        total = 0
                    dest = Path(stage) / f'f{n:03}.gpx'
                    with src.open('rb') as stream, dest.open('xb') as out:
                        shutil.copyfileobj(stream, out, 1024**2)
                    require(digest(dest) == sha, 'changed')
                    total += size
                    pending[dest.relative_to(root).as_posix()] = row
                except (OSError, ValueError) as exc:
                    row['status'] = error(exc)
            await flush()
    return ledger
