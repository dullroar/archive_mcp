"""MCP-16, MCP-17, MCP-18 failure injection."""
import os
import zipfile
from unittest.mock import patch

import extraction
from intake import Rejected
from test_inventory import Scratch
from test_zip import package


class Extraction(Scratch):
    def setUp(self):
        super().setUp()
        self.items = [self.item('part.zip')]
        self.path = self.src / 'part.zip'
        self.path.write_bytes(package([('A/file', b'a'), ('A/file', b'b'), ('A/File', b'c'),
                                       ('A/empty/', b''), ('A/é', b'e'), ('A/e\u0301', b'f'),
                                       ('TRACK_~2.GPX', b'g'), ('dir/' * 67 + 'x', b'long')]))

    def test_mcp_16_resume_and_verify(self):
        original = self.path.read_bytes()
        plan = extraction.build(self.items)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertNotIn('~', plan['rows'][6]['destination'])
        self.assertEqual(plan['bytes'], 10)
        token = plan['token']
        paused = extraction.apply(self.items, token, limit=1)
        self.assertEqual(paused['status'], 'paused')
        for verify in (False, True, False):
            result = extraction.apply(self.items, token, verify=verify)
            self.assertEqual(result['verified'], 8)
        self.assertEqual(original, self.path.read_bytes())
        dest = self.dest / plan['folder'] / plan['rows'][0]['destination']
        dest.write_bytes(b'x')
        with self.assertRaisesRegex(Rejected, 'modified_copy'):
            extraction.apply(self.items, token)
        self.assertEqual(dest.read_bytes(), b'x')
        self.path.rename(self.src / 'moved')
        with self.assertRaises(FileNotFoundError):
            extraction.apply(self.items, token, verify=True)

    def test_mcp_16_selection_disk_race(self):
        self.path.write_bytes(package([('f', b'abc'), ('../bad', b'bad')]))
        plan = extraction.build(self.items)
        self.assertEqual(plan['rejected'], 1)
        with self.assertRaisesRegex(Rejected, 'rejected_entries'):
            extraction.apply(self.items, plan['token'])
        ids = [plan['rows'][0]['id']]
        token = extraction.build(self.items, selected=ids)['token']
        with patch('shutil.disk_usage') as usage, self.assertRaisesRegex(Rejected, 'disk_full'):
            usage.return_value.free = 0
            extraction.apply(self.items, token, selected=ids)
        with patch('os.link', side_effect=FileExistsError), self.assertRaises(FileExistsError):
            extraction.apply(self.items, token, selected=ids)
        self.assertFalse(any(p.is_file() for p in self.dest.rglob('*')))
        self.assertEqual(extraction.apply(self.items, token, selected=ids)['verified'], 1)
        self.path.write_bytes(package([('f', b'new')]))
        with self.assertRaises(Rejected):
            extraction.apply(self.items, token, selected=ids)

    def test_mcp_18_inner_crc(self):
        nested = bytearray(package([('track.gpx', b'track')]))
        nested[nested.index(b'PK\x01\x02') + 16] ^= 1
        self.path.write_bytes(package([('inner.zip', nested)]))
        with self.assertRaises(zipfile.BadZipFile):
            extraction.build(self.items, routes=True)
        self.assertFalse(list(self.dest.iterdir()))

    def test_mcp_16_alias_and_links(self):
        (self.dest / 'file').touch()
        with patch('pathlib.Path.iterdir', return_value=iter([])), self.assertRaisesRegex(Rejected, 'alias'):
            extraction.checked(self.dest, 'file', False, True)
        if os.name == 'nt':
            import ctypes
            import subprocess
            # Exercise the real alias lookup on volumes with 8.3 generation.
            for n in (1, 2):
                long_name = self.dest / f'TRACK_ long name {n}.GPX'
                long_name.write_bytes(b'original')
                buf = ctypes.create_unicode_buffer(4096)
                self.assertTrue(ctypes.windll.kernel32.GetShortPathNameW(str(long_name), buf, 4096))
                alias = type(long_name)(buf.value).name
                if alias != long_name.name:
                    with self.assertRaisesRegex(Rejected, 'alias_collision'):
                        extraction.checked(self.dest, alias, False, True)
                    self.assertEqual(long_name.read_bytes(), b'original')
            link = self.dest / 'junction'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(self.src)], check=True)
        else:
            link = self.dest / 'link'
            link.symlink_to(self.src)
        with self.assertRaisesRegex(Rejected, 'link'):
            extraction.checked(self.dest, link.name, True, True)
