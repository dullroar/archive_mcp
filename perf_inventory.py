"""MCP-58 real-codec workload. Generate only synthetic inputs, then page without further scans."""
import time
from unittest.mock import patch

import inventories
import server
from test_inventories import write_7z, write_tar
from test_inventory import Scratch


def main():
    fixture = Scratch()
    fixture.setUp()
    try:
        items = []
        for i in range(20):
            name = f'{i}.7z' if i < 14 else f'{i}.txz'
            (write_7z if i < 14 else write_tar)(fixture.src / name, 2755 + (i < 7))
            items.append(server.Input(**fixture.item(name)))
        before = set(fixture.src.iterdir())
        start = time.monotonic()
        page = server.list_members(items, mode='hash', limit=200)
        assert page['content_verified'] and page['total'] == 55107, page['errors']
        scanned = time.monotonic()
        seen = set()
        pages = 0
        with patch.object(inventories, '_build', side_effect=AssertionError('unexpected rescan')):
            while True:
                pages += 1
                seen.update(row['id'] for row in page['rows'])
                if page['next'] is None:
                    break
                page = server.list_members(items, mode='hash', limit=200, start=page['next'],
                                           inventory_digest=page['inventory_digest'])
        assert len(seen) == 55107 and pages == 276
        assert set(fixture.src.iterdir()) == before and not any(fixture.dest.iterdir())
        print('members', len(seen), 'pages', pages, 'scan', round(scanned-start, 2),
              'continuations', round(time.monotonic()-scanned, 2))
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    main()
