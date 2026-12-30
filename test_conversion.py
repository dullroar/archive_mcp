"""Exercise real codecs with synthetic, disjoint roots."""
import bz2
import gzip
import io
import tarfile
from unittest.mock import patch
import zipfile

import archives
import conversion
import intake
import mcp_fs_policy as fs
from test_inventory import Scratch


class Formats(Scratch):
    def setUp(self):
        super().setUp()
        self.make_zip(['nested/café.txt', 'empty/', 'zero'])

    def make_zip(self, names):
        with zipfile.ZipFile(self.src / 'source.zip', 'w') as archive:
            for name in names:
                archive.writestr(name, b'' if name.endswith('/') or name == 'zero' else b'abc')

    def run_conversion(self, source, destination, to):
        args = self.item(source), destination, to
        preview = conversion.convert(*args)
        self.assertEqual(preview['status'], 'preview')
        self.assertEqual(list(self.dest.iterdir()), [])
        result = conversion.convert(*args, preview['token'])
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(preview['manifest_sha256'], result['manifest_sha256'])
        if to != 'folder':
            self.assertEqual(result['sha256'], intake.digest(self.dest / destination))
        return result

    def test_round_trip(self):
        info = conversion.formats()
        self.assertTrue({'tar', 'zip', '7z', 'cpio', 'folder'} <= set(info['write']))
        original = path = 'source.zip'
        checksum = intake.digest(self.src / original)
        for index, fmt in enumerate(['tar.bz2', '7z', 'tar.xz', 'cpio', 'tar.zst', 'zip',
                                     'tgz', 'tar', 'zip.gz.bz2', 'folder']):
            with self.subTest(fmt=fmt):
                dest = f'{index}.{fmt}'
                result = self.run_conversion(path, dest, fmt)
                self.assertEqual(result['expanded_bytes'], 3)
                self.assertEqual(len(result['rows']), 3)
                (self.dest / dest).rename(self.src / dest)
                path = dest
        self.assertEqual((self.src / path / 'nested/café.txt').read_bytes(), b'abc')
        self.assertTrue((self.src / path / 'empty').is_dir())
        self.assertEqual((self.src / path / 'zero').read_bytes(), b'')
        self.assertEqual(intake.digest(self.src / original), checksum)

    def test_single_streams(self):
        (self.src / 'sample.txt.bz2').write_bytes(bz2.compress(b'content'))
        self.run_conversion('sample.txt.bz2', 'note.gz', 'gzip')
        self.assertEqual(gzip.decompress((self.dest / 'note.gz').read_bytes()), b'content')
        (self.dest / 'note.gz').rename(self.src / 'note.gz')
        self.run_conversion('note.gz', 'new.zip', 'zip')
        with zipfile.ZipFile(self.dest / 'new.zip') as archive:
            self.assertEqual(archive.read('note'), b'content')
        (self.dest / 'new.zip').rename(self.src / 'new.zip')
        self.run_conversion('sample.txt.bz2', 'tree', 'folder')
        self.assertEqual((self.dest / 'tree/sample.txt').read_bytes(), b'content')
        with self.assertRaisesRegex(intake.Rejected, 'single_file_required'):
            conversion.convert(self.item('source.zip'), 'no.bz2', 'bz2')

    def test_plan_and_collision(self):
        args = self.item('source.zip'), 'dest.tar.gz', 'tar.gz'
        token = conversion.convert(*args)['token']
        with self.assertRaisesRegex(intake.Rejected, 'plan_changed'):
            conversion.convert(args[0], 'else.tar.gz', 'tar.gz', token)
        self.make_zip(['other'])
        with self.assertRaisesRegex(intake.Rejected, 'plan_changed'):
            conversion.convert(*args, token)
        self.assertEqual(list(self.dest.iterdir()), [])
        (self.dest / 'dest.tar.gz').write_bytes(b'existing')
        with self.assertRaisesRegex(intake.Rejected, 'collision'):
            conversion.convert(*args, token)
        self.assertEqual((self.dest / 'dest.tar.gz').read_bytes(), b'existing')

    def test_unsafe_members(self):
        for names in [['../x'], ['/x'], ['C:/x'], ['CON'], ['a', 'A'], ['a/x', 'a'],
                      ['a', 'a/b'], ['X/y', 'x/z'], ['a/./b'], ['.env'], ['.hidden']]:
            self.make_zip(names)
            with self.subTest(names=names), self.assertRaises((intake.Rejected, fs.Denied)):
                conversion.convert(self.item('source.zip'), 'unpacked', 'folder')
        for mode in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE):
            with tarfile.open(self.src / 'links.tar', 'w') as archive:
                entry = tarfile.TarInfo('x')
                entry.type = mode
                entry.linkname = 'other'
                archive.addfile(entry)
            with self.subTest(mode=mode), self.assertRaises(intake.Rejected):
                conversion.convert(self.item('links.tar'), 'no.zip', 'zip')
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_external_tar(self):
        with tarfile.open(self.src / 'example.tbz2', 'w:bz2') as archive:
            entry = tarfile.TarInfo('./')
            entry.type = tarfile.DIRTYPE
            archive.addfile(entry)
            entry = tarfile.TarInfo('./file.txt')
            entry.size = 4
            archive.addfile(entry, io.BytesIO(b'data'))
        self.run_conversion('example.tbz2', 'tree', 'folder')
        self.assertEqual((self.dest / 'tree/file.txt').read_bytes(), b'data')

    def test_limits_and_corruption(self):
        (self.src / 'bad.tar.gz').write_bytes(gzip.compress(b'garbage'))
        (self.src / 'large.bz2').write_bytes(bz2.compress(b'a' * 10000))
        (self.src / 'many').write_bytes(gzip.compress(gzip.compress(gzip.compress(gzip.compress(b'x')))))
        for path, reason in [('bad.tar.gz', 'invalid_archive'), ('many', 'nesting_limit')]:
            with self.assertRaisesRegex(intake.Rejected, reason):
                conversion.convert(self.item(path), 'dest', 'folder')
        with patch.object(archives, 'MAX_EXPANDED', 2):
            for path in ('source.zip', 'large.bz2'):
                with self.assertRaisesRegex(intake.Rejected, 'expanded_limit'):
                    conversion.convert(self.item(path), 'dest', 'folder')
        args = self.item('source.zip'), 'out.zip', 'zip'
        preview = conversion.convert(*args)
        with patch.object(conversion, 'pack', side_effect=lambda p, *_: p.write_bytes(b'invalid')):
            with self.assertRaises(intake.Rejected):
                conversion.convert(*args, preview['token'])
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_missing_native_library(self):
        with patch.object(conversion, 'libarchive', None):
            self.assertEqual(conversion.formats()['write'], ['zip', 'folder'])
            with self.assertRaisesRegex(intake.Rejected, 'unsupported_target'):
                conversion.convert(self.item('source.zip'), 'out.7z', '7z')
            self.run_conversion('source.zip', 'tree', 'folder')
