"""Explicit synthetic 32,679-member paging check. Run with the Archive interpreter."""
import time
import zipfile
from unittest.mock import patch

import archives
import jobs
import mcp_fs_policy as fs
from test_inventory import Scratch


def main():
    scratch = Scratch()
    scratch.setUp()
    try:
        with zipfile.ZipFile(scratch.src / 'large.zip', 'x', zipfile.ZIP_DEFLATED) as archive:
            for i in range(32679):
                archive.writestr(f'blob-{i:05}', str(i))
        items = [scratch.item('large.zip')]
        start = time.monotonic()
        with fs.scope():
            page = jobs.page(items)
            pages, count = 1, len(page['rows'])
            built = time.monotonic()
            with patch.object(archives, 'visit', side_effect=AssertionError('unexpected ZIP read')):
                while page['next_cursor']:
                    page = jobs.page(items, cursor=page['next_cursor'])
                    pages += 1
                    count += len(page['rows'])
            assert (pages, count) == (164, 32679)
            print(pages, count, 'build seconds', round(built-start, 2),
                  'remaining pages seconds', round(time.monotonic()-built, 2))
    finally:
        scratch.doCleanups()


if __name__ == '__main__':
    main()
