"""MCP-66. Only explicit Takeout album IDs may use opaque destinations."""
import hashlib
import json
import stat
import zipfile

import archives
import extraction
from intake import Rejected
from test_inventory import Scratch
from test_zip import package


class AlbumSpaces(Scratch):
    def setUp(self):
        super().setUp()
        self.item_zip = self.item('input.zip')
        self.path = self.src / 'input.zip'
        self.prefix = 'Takeout/Google Photos/'
        self.name = self.prefix + 'Example /photo.jpg.supplemental-metadata.json'

    def put(self, entries):
        self.path.write_bytes(package(entries))
        return archives.visit(self.item_zip, 'hash')['rows']

    def test_preview_apply_verify_separate_names(self):
        data = [b'{"id":1}', b'{"id":2}', b'{"id":3}', b'pixels']
        paths = [self.name, self.name.replace(' /', '/'), self.name, self.prefix + 'Example  /photo.jpg']
        rows = self.put(list(zip(paths, data)))
        self.assertEqual([r['status'] for r in rows], ['unsafe_path', 'ok', 'unsafe_path', 'unsafe_path'])
        self.assertNotIn('sha256', rows[0])
        items = [self.item_zip]
        regular = extraction.build(items, selected=[rows[1]['id']])
        self.assertEqual(extraction.apply(items, regular['token'], selected=[rows[1]['id']])['verified'], 1)
        ids = [rows[k]['id'] for k in (0, 2, 3)]
        args = dict(selected=ids, recover_album_spaces=True)
        plan = extraction.build(items, **args)
        folder = self.dest / plan['folder']
        self.assertFalse(folder.exists())
        self.assertEqual(len(set(r['destination'] for r in plan['rows'])), 3)
        self.assertEqual(plan['rejected'], 0)
        with self.assertRaises(Rejected):
            extraction.apply(items, plan['token'], selected=ids)
        with self.assertRaises(Rejected):
            extraction.apply(items, plan['token'], selected=ids[:1], recover_album_spaces=True)
        self.assertFalse(folder.exists())
        before = self.path.read_bytes()
        self.assertEqual(extraction.apply(items, plan['token'], limit=1, **args)['remaining'], 2)
        for verify in (False, True):
            self.assertEqual(extraction.apply(items, plan['token'], verify=verify, **args)['verified'], 3)
        self.assertEqual(before, self.path.read_bytes())
        ledger = [json.loads(line) for line in (folder/'ledger.jsonl').read_text().splitlines()]
        self.assertEqual(ledger, plan['rows'])
        for r, i in zip(ledger, (0, 2, 3), strict=True):
            self.assertEqual(r['name'], paths[i])
            self.assertEqual(r['recovery_reason'], 'takeout_album_trailing_space')
            self.assertEqual(r['destination'], 'member-' + rows[i]['id'] + '.bin')
            self.assertTrue(r['crc32_verified'])
            self.assertEqual(r['outer_sha256'], hashlib.sha256(before).hexdigest())
            self.assertEqual(r['sha256'], hashlib.sha256(data[i]).hexdigest())
            self.assertEqual((folder/r['destination']).read_bytes(), data[i])
        self.assertEqual(extraction.build(items)['rejected'], 3)
        self.assertEqual((self.dest/regular['folder']/regular['rows'][0]['destination']).read_bytes(), data[1])

    def test_forbidden_members_and_selections(self):
        invalid = ['../x', '.. /x', ' /x', 'bad. /x', 'CON /x', 'LPT1 /x', 'x /NUL.txt',
                   'x /../f', 'x /sub/f', 'x /a:b', 'x /file.', 'x /f ', 'x /a\\b', 'x /..',
                   'x /', 'x /a|b', 'x/f', 'x /a?b', 'x /a:b:$DATA', 'C: /f']
        bad = [self.prefix + v for v in invalid] + ['/' + self.name, 'D:/' + self.name,
                                                      'not-takeout/Google Photos/x /f']
        for mode in (stat.S_IFLNK, stat.S_IFCHR, stat.S_IFBLK):
            entry = zipfile.ZipInfo(self.name)
            entry.external_attr = (mode | 0o600) << 16
            bad.append(entry)
        rows = self.put([(path, b'') for path in bad])
        args = dict(selected=[r['id'] for r in rows], recover_album_spaces=True)
        plan = extraction.build([self.item_zip], **args)
        self.assertEqual(plan['rejected'], len(bad))
        self.assertFalse(any('sha256' in r or 'destination' in r for r in plan['rows']))
        with self.assertRaisesRegex(Rejected, 'rejected_entries'):
            extraction.apply([self.item_zip], plan['token'], **args)
        with self.assertRaisesRegex(Rejected, 'selection'):
            extraction.build([self.item_zip], recover_album_spaces=True)
        with self.assertRaisesRegex(Rejected, 'selection'):
            extraction.build([self.item_zip], routes=True, **args)
        self.assertFalse(list(self.dest.iterdir()))

    def test_change_and_collision(self):
        rows = self.put([(self.name, b'original')])
        args = dict(selected=[rows[0]['id']], recover_album_spaces=True)
        items = [self.item_zip]
        plan = extraction.build(items, **args)
        folder = self.dest / plan['folder']
        folder.mkdir()
        dest = folder / plan['rows'][0]['destination']
        dest.write_bytes(b'conflict')
        with self.assertRaisesRegex(Rejected, 'modified_copy'):
            extraction.apply(items, plan['token'], **args)
        self.assertEqual(dest.read_bytes(), b'conflict')
        self.put([(self.name, b'changed')])
        with self.assertRaisesRegex(Rejected, 'selection|plan_changed'):
            extraction.apply(items, plan['token'], **args)
        self.assertFalse((folder/'ledger.jsonl').exists())

    def test_periods_are_separate_and_preserve_album_spelling(self):
        albums = ['Sample.', 'Sample...', 'Sample', 'Sample ', 'Sample.']
        entries = [(self.prefix + name + '/item.heic', bytes([i])) for i, name in enumerate(albums)]
        entries.append((self.prefix + 'Sample.../metadata.json', b'{}'))
        rows = self.put(entries)
        original = self.path.read_bytes()
        self.assertEqual([r['status'] for r in rows], ['unsafe_path', 'unsafe_path', 'ok',
                                                      'unsafe_path', 'unsafe_path', 'unsafe_path'])
        indexes = (0, 1, 4, 5)
        ids = [rows[i]['id'] for i in indexes]
        items = [self.item_zip]
        args = dict(selected=ids, recover_album_periods=True)
        for flag in ({}, {'recover_album_spaces': True}):
            rejected = extraction.build(items, selected=ids, **flag)
            self.assertEqual(rejected['rejected'], len(ids))
            self.assertTrue(all('sha256' not in row for row in rejected['rows']))
        plan = extraction.build(items, **args)
        self.assertEqual(plan['rejected'], 0)
        folder = self.dest / plan['folder']
        for flag in ({}, {'recover_album_spaces': True}):
            with self.assertRaisesRegex(Rejected, 'plan_changed'):
                extraction.apply(items, plan['token'], selected=ids, **flag)
        self.assertFalse(folder.exists())
        self.assertEqual(extraction.apply(items, plan['token'], limit=1, **args)['remaining'], 3)
        for verify in (False, True):
            result = extraction.apply(items, plan['token'], verify=verify, **args)
            self.assertEqual(result['verified'], len(ids))
        self.assertEqual(original, self.path.read_bytes())
        ledger = [json.loads(s) for s in (folder / 'ledger.jsonl').read_text().splitlines()]
        self.assertEqual(ledger, plan['rows'])
        self.assertEqual({p.name for p in folder.iterdir()}, {'ledger.jsonl', *('member-' + i + '.bin' for i in ids)})
        for row, i in zip(ledger, indexes, strict=True):
            name, data = entries[i]
            self.assertEqual(row['name'], name)
            self.assertEqual(row['recovery_reason'], 'takeout_album_trailing_period')
            self.assertTrue(row['crc32_verified'])
            self.assertEqual(row['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual((folder / row['destination']).read_bytes(), data)
        self.assertEqual(extraction.build(items)['rejected'], 5)

    def test_period_recovery_rejects_other_issues_and_ambiguous_flags(self):
        bad = ['./x', '../x', '.../x', 'Sample ./x', 'Sample. /x', 'Sample /x', 'AUX./x',
               'Com1.../x', 'x./LPT2.txt', 'x./../f', 'x./sub/f', 'x./file.', 'x./f ',
               'x./a:b', 'x./a\\b', 'x./', 'x/f', 'x./..', 'x./a?b', 'x./a:b:$DATA',
               'x' * 240 + './x', 'a\\b./x']
        paths = [self.prefix + v for v in bad] + ['Other/Google Photos/A./x', 'Takeout/Drive/A./x']
        link = zipfile.ZipInfo(self.prefix + 'Example./item')
        link.external_attr = (stat.S_IFLNK | 0o600) << 16
        rows = self.put([(path, b'') for path in paths + [link]])
        items = [self.item_zip]
        args = dict(selected=[r['id'] for r in rows], recover_album_periods=True)
        plan = extraction.build(items, **args)
        self.assertEqual(plan['rejected'], len(rows))
        self.assertFalse(any('destination' in r or 'sha256' in r for r in plan['rows']))
        with self.assertRaisesRegex(Rejected, 'rejected_entries'):
            extraction.apply(items, plan['token'], **args)
        for extra in ({'routes': True}, {'recover_album_spaces': True}, {'selected': []},
                      {'selected': None}, {'selected': args['selected'][:1] * 2}):
            with self.assertRaisesRegex(Rejected, 'selection'):
                extraction.build(items, **(args | extra))
        with self.assertRaisesRegex(Rejected, 'selection'):
            extraction.build(items + [self.item('other.zip')], **args)
        self.assertFalse(list(self.dest.iterdir()))
