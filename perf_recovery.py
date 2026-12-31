"""Build and reload a private synthetic 78,190-path restore overlay."""
import json
import time

import mcp_fs_policy as fs
import recovery
from test_recovery import Recovery


def main():
    sample = Recovery()
    sample.setUp()
    try:
        start = time.monotonic()
        sample.aliases = [dict(sample.aliases[(0, 2, 4)[n % 3]], id=str(n), path=f'folder/{n}')
                          for n in range(78190)]
        with fs.scope():
            overlay = sample.preview()
            path = recovery.pin(sample.src, overlay, overlay['token'], sample.dest)
            saved = json.loads(path.read_bytes())
            recovery.verify(sample.src, saved, overlay['token'])
            assert saved['counts']['restore'] == len(saved['aliases']) == 78190
            print(saved['counts'], 'seconds', round(time.monotonic() - start, 2))
    finally:
        sample.doCleanups()


if __name__ == '__main__':
    main()
