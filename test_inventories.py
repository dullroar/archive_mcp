"""Read-only container inventory. Every fixture is synthetic."""
import base64
import hashlib
import io
import lzma
import tarfile
from unittest.mock import patch

import conversion
import intake
import inventories
import mcp_fs_policy as fs
from test_inventory import Scratch
from test_zip import package

# Empty test environment, synthetic one-file archive with an encrypted header.
ENCRYPTED = base64.b64decode('N3q8ryccAAQutOTfgAAAAAAAAAAoAAAAAAAAANa8qufPxaY7urs4auwTIvIEZD6p9UjinTU/tGAe7oqFGWu3qiY8aaqtRfuRddSrEfs0Xjsk2hzRKjH+xq85Ots9A9vxtkY23Z4RIvH0dAWz8BKg97Etxl0dZMwuZ76cXY3PSjCyU8++5UmQp+NoQne90KRyjAMFNZS4q2agSZxAHqUB3xcGEAEJcAAHCwEAASQG8QcBElMPJ1lyT08YA4mIzC76HAGxygxrAAA=')


def write_7z(path, count):
    with conversion.libarchive.file_writer(str(path), '7zip') as archive:
        for index in range(count):
            archive.add_file_from_memory(f'café-{index}', 1, b'v')


def write_tar(path, count, unsafe=False):
    with tarfile.open(path, 'w:xz') as archive:
        for index in range(count):
            item = tarfile.TarInfo(f'folder/{index}.txt')
            item.size = 1
            item.mtime = 1700000000
            archive.addfile(item, io.BytesIO(b't'))
        if unsafe:
            for name in ['folder/0.txt', 'FOLDER/0.txt', '../out']:
                archive.addfile(tarfile.TarInfo(name))
            link = tarfile.TarInfo('outside')
            link.type = tarfile.SYMTYPE
            link.linkname = '../never'
            archive.addfile(link)


class InventoryTests(Scratch):
    def test_inventory(self):
        write_7z(self.src / 'renamed', 4)
        write_tar(self.src / 'other.txz', 3)
        (self.src / 'part.zip').write_bytes(package([('item', b'x')]))
        items = list(map(self.item, ['renamed', 'other.txz', 'part.zip']))
        original = sorted(self.src.iterdir())
        report = inventories.inventory(items)
        self.assertEqual([r['format'] for r in report['archives']], ['7z', 'tar.xz', 'zip'], report['errors'])
        self.assertTrue(report['complete'], report['errors'])
        self.assertFalse(report['content_verified'])
        self.assertEqual(len(report['rows']), 8)
        self.assertEqual(report['rows'][0]['safe_path'], 'café-0')
        self.assertIsNone(report['rows'][0]['compressed'])
        self.assertEqual(report['rows'][4]['modified']['zone'], 'UTC')
        self.assertEqual(report['rows'][-1]['checksum']['algorithm'], 'crc32')
        self.assertFalse(any(row['bytes_read_for_hash'] for row in report['rows']))
        digest = report['inventory_digest']
        with patch.object(inventories, '_build', side_effect=AssertionError('unexpected read')):
            self.assertEqual(inventories.inventory(items, expected=digest), report)
            for args in [(items, True), (items[::-1], False)]:
                with self.assertRaisesRegex(intake.Rejected, 'stale_inventory'):
                    inventories.inventory(*args, expected=digest)
        hashed = inventories.inventory(items, True)
        self.assertTrue(hashed['content_verified'], hashed['errors'])
        self.assertEqual(hashed['rows'][0]['sha256'], hashlib.sha256(b'v').hexdigest())
        self.assertTrue(all(r['bytes_read_for_hash'] for r in hashed['rows']))
        self.assertEqual(sorted(self.src.iterdir()), original)
        self.assertEqual(list(self.dest.iterdir()), [])
        (self.src / 'renamed').write_bytes(b'changed')
        with self.assertRaisesRegex(intake.Rejected, 'stale_inventory'):
            inventories.inventory(items, True, hashed['inventory_digest'])

    def test_reasons(self):
        write_tar(self.src / 'bad.tar.xz', 1, unsafe=True)
        data = (self.src / 'bad.tar.xz').read_bytes()
        for name, payload in [('cut', data[:-12]), ('raw', lzma.compress(b'hello')),
                              ('secret', ENCRYPTED), ('bad.7z.001', b'7z'), ('broken', data[:9] + b'wrong')]:
            (self.src / name).write_bytes(payload)
        result = inventories.inventory([self.item(name) for name in
                                        ('bad.tar.xz', 'cut', 'raw', 'secret', 'bad.7z.001', 'broken')])
        reasons = [r['reasons'] for r in result['archives']]
        self.assertTrue(all(reasons), reasons)
        self.assertTrue({'duplicate_name', 'member_collision', 'unsafe_path', 'link'} <= set(reasons[0]), reasons)
        self.assertIn('standalone_xz', reasons[2])
        self.assertIn('encrypted_header', reasons[3])
        self.assertIn('split_volume', reasons[4])
        self.assertFalse(result['complete'] or result['content_verified'])
        self.assertFalse(list(self.dest.iterdir()))
        with fs.scope(allow_hydration=True), self.assertRaisesRegex(intake.Rejected, 'no_hydration'):
            inventories.inventory([self.item('raw')])

    def test_limits(self):
        write_tar(self.src / 'test.txz', 3)
        items = [self.item('test.txz')]
        for module, attr, bound, code in [
                (inventories, 'SECONDS', 0, 'deadline'),
                (inventories, 'MAX_ROWS', 2, 'entry_limit'),
                (inventories, 'MAX_REPORT', 1100, 'report_limit'),
                (inventories.archives, 'MAX_EXPANDED', 10, 'expanded_limit')]:
            with patch.object(module, attr, bound):
                report = inventories.inventory(items, True)
                self.assertIn(code, report['archives'][0]['reasons'])
                self.assertFalse(report['content_verified'] or report['complete'])
        with self.assertRaisesRegex(intake.Rejected, 'selection'):
            inventories.inventory([self.item(str(n)) for n in range(33)])
