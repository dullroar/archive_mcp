"""Synthetic metadata manifests and local shortcuts. Never invoke a shortcut."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import intake
import mcp_fs_policy as fs
import ranked_folders as ranked
from test_inventory import Scratch


class RankedFolders(Scratch):
    def setUp(self):
        super().setUp()
        self.manifest = self.src.parent / 'rank.json'
        rows = []
        for rank, name in enumerate(("O'Brien/cloud", "O'Brien/same.bin", '東京/same.bin'), 1):
            path = self.src / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'x' * (2 if rank == 1 else 1))
            folder = path.parent.stat()
            info = path.stat()
            parent = ranked.fingerprint([folder.st_dev, folder.st_ino])
            key = ([parent, name, info.st_size, info.st_mtime_ns] if rank == 1
                   else [info.st_dev, info.st_ino])
            rows.append(dict(path=name, folder=path.parent.name, arguments='', rank=rank,
                             id=ranked.fingerprint([str(self.src), name]), folder_id=parent,
                             file_id=ranked.fingerprint(key), placeholder=rank == 1,
                             identity_kind='snapshot' if rank == 1 else 'filesystem',
                             logical_bytes=info.st_size, display_size=f'{info.st_size} B',
                             modified_ns=info.st_mtime_ns))
        self.data = dict(format='ranked-folders-v1', root_id=ranked.fingerprint(str(self.src)),
                         coverage={'status': 'ok'}, rows=rows)
        original = fs.check

        def check(path, **kwargs):
            if path.name == 'cloud':
                raise fs.Denied('hydration_required')
            return original(path, **kwargs)

        patched = patch.object(fs, 'check', check)
        patched.start()
        self.addCleanup(patched.stop)

    def prepare(self):
        self.manifest.write_text(json.dumps(self.data), encoding='utf8')
        return self.src, self.manifest, intake.digest(self.manifest), self.dest

    def test_links(self):
        args = self.prepare()
        original = Path.open

        def guard(path, *args, **kwargs):
            self.assertFalse(path.is_relative_to(self.src), 'content read')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', guard):
            plan = ranked.preview(*args, share=r'\\example\documents')
            self.assertEqual(plan, ranked.preview(*args, share=r'\\example\documents'))
            links = plan['links']
            self.assertEqual(len({l['name'] for l in links}), 3)
            self.assertEqual([l['logical_bytes'] for l in links], [2, 1, 1])
            self.assertEqual(links[0]['target'], links[1]['target'])
            self.assertEqual(links[2]['unc_text'], r'\\example\documents\東京')
            self.assertTrue(all(Path(l['target']).is_dir() and l['arguments'] == '' for l in links))
            if os.name == 'nt':
                self.assertEqual(ranked.apply(plan, plan['token'])['verified'], 3)
                for link in links:
                    self.assertEqual(ranked.shell_link(self.dest / link['name']), (link['target'], ''))
            else:
                with self.assertRaisesRegex(intake.Rejected, 'windows_required'):
                    ranked.apply(plan, plan['token'])

    def test_local_output_under_scan_root(self):
        output = self.src / 'private-shortcuts'
        output.mkdir()
        args = self.prepare()
        local = ranked.preview(*args[:3], output)
        self.assertEqual(len(local['links']), 3)
        self.assertFalse(list(output.iterdir()))
        with self.assertRaisesRegex(intake.Rejected, 'output_directory'):
            ranked.preview(*args[:3], self.src)

    def test_stale(self):
        args = self.prepare()
        with self.assertRaisesRegex(intake.Rejected, 'invalid_share'):
            ranked.preview(*args, share=r'\\example\C$')
        plan = ranked.preview(*args)
        first = self.dest / plan['links'][0]['name']
        first.write_bytes(b'custom')
        with self.assertRaisesRegex(intake.Rejected, 'collision'):
            ranked.apply(plan, plan['token'])
        self.assertEqual(first.read_bytes(), b'custom')
        first.rename(self.dest / 'custom.lnk')
        (self.src / '東京').rename(self.src / 'moved')
        with self.assertRaises((OSError, ValueError)):
            ranked.apply(plan, plan['token'])
        self.assertEqual(len(list(self.dest.iterdir())), 1)

    def test_untrusted(self):
        args = self.prepare()
        self.manifest.write_bytes(b'changed')
        with self.assertRaisesRegex(intake.Rejected, 'manifest_changed'):
            ranked.preview(*args)
        for change in (dict(arguments='run'), dict(folder='../outside'), dict(path='../file'),
                       dict(file_id='0'*64), dict(folder_id='0'*64), dict(logical_bytes=7)):
            row = self.data['rows'][0]
            self.data['rows'][0] = dict(row, **change)
            with self.assertRaises(ValueError):
                ranked.preview(*self.prepare())
            self.data['rows'][0] = row
