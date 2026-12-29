"""MCP-05 through MCP-07 and MCP-17/18."""
import io
import stat
import warnings
import zipfile
from unittest.mock import patch

import archives
import intake
from test_inventory import Scratch


def package(entries, force=False):
    b = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(b, 'w', zipfile.ZIP_DEFLATED) as z:
        warnings.simplefilter('ignore', UserWarning)
        for name, data in entries:
            with z.open(name, 'w', force_zip64=force) as stream:
                stream.write(data)
    return b.getvalue()


class Zip(Scratch):
    def put(self, name, data):
        (self.src / name).write_bytes(data)
        return self.item(name)

    def test_mcp_05_06_07(self):
        a = self.put('part1', package([('A!/photo.jpg', b'abc'), ('A!/photo.jpg', b'xyz'),
                                      ('A!/metadata.json', b'{"title":""}')]))
        b = self.put('part2', package([('A!/other.jpg', b'abc'),
                    ('A!/photo.jpg.supplemental-metadata(1).json', b'{"title":"photo.jpg"}')]))
        groups = archives.associations(sum([archives.visit(i, 'albums')['rows'] for i in (a, b)], []))
        self.assertEqual(groups[2]['album_title'], '')
        self.assertEqual(len(groups[-1]['candidates']), 2)
        self.assertTrue(groups[-1]['review'])
        self.assertNotEqual(groups[0]['id'], groups[1]['id'])
        loose = self.put('different.bin', b'abc')
        rows = archives.visit(a, 'hash')['rows']
        self.assertFalse(intake.duplicates(rows))
        rows += archives.visit(b, 'hash')['rows'] + intake.manifest([loose], hashes=True)['rows']
        duplicates = intake.duplicates(rows)
        self.assertEqual(len(duplicates[0]['locations']), 3)
        self.assertIsNone(duplicates[0]['reclaimable_bytes'])

    def test_mcp_17_zip64(self):
        with patch.object(zipfile, 'ZIP64_LIMIT', 8):
            item = self.put('big', package([('ü', b'0123456789')], True))
        self.assertEqual(archives.visit(item, 'hash')['format'], 'zip64')
        prefixed = b'prefix' + (self.src / 'big').read_bytes()
        with self.assertRaisesRegex(intake.Rejected, 'unsupported_layout'):
            archives.visit(self.put('prefixed64', prefixed))

    def test_mcp_17_missing_volume_and_encryption(self):
        raw = bytearray(package([('first', b'abc')]))
        end = raw.index(b'PK\x05\x06')
        raw[end + 4] = 1
        with self.assertRaisesRegex(intake.Rejected, 'split_volume'):
            archives.visit(self.put('part', raw))
        raw[end + 4] = 0
        raw[raw.index(b'PK\x01\x02') + 8] |= 1
        self.assertEqual(archives.visit(self.put('encrypted', raw))['rows'][0]['status'], 'encrypted')
        with self.assertRaisesRegex(intake.Rejected, 'unsupported_layout'):
            archives.visit(self.put('prefixed', b'x' + raw))

    def test_mcp_18(self):
        nested = package([('route.gpx', b'a'), ('route.gpx', b'b'), ('other', b'private')])
        item = self.put('outer', package([('account.txt', b'private'), ('upload.zip', nested),
                                        ('map.zip', package([('route.kml', b'c')]))]))
        rows = archives.visit(item, 'routes', deep=True)['rows']
        self.assertEqual(len(rows), 3)
        self.assertNotIn('private', repr(rows))
        self.assertNotIn('account', repr(rows))
        self.assertEqual(rows[1]['index'], 1)
        self.assertEqual(len(rows[0]['chain'][0]['sha256']), 64)
        with patch.object(archives, 'MAX_NESTED', 1), self.assertRaises(intake.Rejected):
            archives.visit(item, 'routes', deep=True)
        with patch.object(archives, 'MAX_ENTRIES', 1), self.assertRaises(intake.Rejected):
            archives.visit(item, 'routes', deep=True)

    def test_mcp_17_bad_members(self):
        link = zipfile.ZipInfo('link')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        item = self.put('bad', package([(name, b'x') for name in
                            (link, '../a', 'x:ads', '/root', 'CON.txt', 'a!b', 'C:/dir')]).replace(b'a!b', b'a\\b'))
        self.assertTrue(all(r['status'] != 'ok' for r in archives.visit(item)['rows']))
        with self.assertRaises(intake.Rejected):
            archives.visit(item, 'routes', deep=True)
