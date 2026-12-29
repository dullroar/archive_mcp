"""Synthetic, private job roots for MCP-38 through MCP-40."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from host import Host, ToolFailure
from intake import digest, Rejected
from review import Selection, Target, sparse_review


class Review(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_group_override_and_undo(self):
        paths = ['same.heic', 'same.jpg'] + [f'{i}.jpg' for i in range(11)]
        targets = []
        for n, name in enumerate(paths, 1):
            path = self.root / name
            path.write_bytes(b'same' if n > 1 else b'original')
            targets.append(Target(str(n), name, digest(path), n, 'burst'))
        selection = Selection(self.root, tuple(targets), frozenset({'one', 'two'}))
        empty = dict(version=1, decisions=[])
        group = selection.choose(empty, '1', 'one', group=True)
        self.assertEqual(selection.labels(group), {str(n): 'one' for n in range(1, 14)})
        changed = selection.choose(group, '2', 'two')
        self.assertEqual(selection.labels(changed)['2'], 'two')
        self.assertEqual(selection.labels(changed)['3'], 'one')
        undo = selection.choose(changed, '1', None)
        self.assertNotIn('1', selection.labels(undo))
        self.assertEqual(selection.choose(undo, '3', None, group=True), empty)
        first = group['decisions'][0]
        for bad in (dict(sha256='0'*64), dict(number=3), dict(target_id='other'),
                    dict(decision='unknown'), dict(delete=True), dict(path='../outside')):
            with self.assertRaises(Rejected):
                selection.labels(dict(version=1, decisions=[first | bad]))
        with self.assertRaises(Rejected):
            selection.labels(dict(version=1, decisions=[first, first]))
        self.assertEqual(sorted(paths), sorted(p.name for p in self.root.iterdir()))
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(Rejected, 'changed'):
            selection.labels(group)

    async def test_prior_occurrences_and_denials(self):
        host = Host({}, {'job': self.root}, {}, self.root / 'state')
        path = self.root / 'image.heic'
        path.write_bytes(b'original')
        preview = self.root / 'checked.png'
        preview.write_bytes(b'preview')
        sha = digest(path)
        ids = ['first', 'repeat', 'missing', 'stale', 'wrong_id', 'denied', 'jpeg', 'damaged']
        records = [dict(id=sid, root='job', path=path.name, sha256=sha) for sid in ids]
        records[6]['path'] = 'image.jpg'
        prior = {sid: dict(id=sid, source_sha256=sha, output=preview.name,
                           status='successful', sha256=digest(preview)) for sid in ids}
        del prior['missing']
        prior['stale']['source_sha256'] = '0'*64
        prior['wrong_id']['id'] = 'first'

        async def call(server, tool, **args):
            if tool == 'verify_decode':
                return dict(preservation_ok=True, width=100, height=50, mime_type='image/png')
            rows = [dict(index=i, input_root=str(self.root), input_path=path.name, source_sha256=sha,
                         code='unsupported_capability', status='error', reason='decoder_unavailable')
                    for i in range(len(ids))]
            rows[5] = dict(index=5, status='error', code='invalid_input')
            rows[6] = dict(index=6, status='ok')
            rows[7]['reason'] = 'corrupt_source'
            return dict(results=rows, status='partial')

        host.call = AsyncMock(side_effect=call)
        rows = (await sparse_review(host, records, 'out', prior))['results']
        self.assertEqual(host.call.await_count, 3)
        self.assertEqual([r['preview']['target_id'] for r in rows if 'preview' in r], ids[:2])
        self.assertEqual(rows[1]['preview']['provenance'], 'prior')
        self.assertEqual(rows[0]['preview']['width'], 100)
        self.assertEqual([r.get('prior_preview') for r in rows[2:]], ['missing', 'rejected', 'rejected', None, None, None])
        preview.write_bytes(b'stale')
        rows = (await sparse_review(host, records, 'out', prior))['results']
        self.assertFalse(any('preview' in r for r in rows))
        self.assertEqual(host.call.await_count, 4)

    def test_thumbnail_failure_stage(self):
        error = ToolFailure('ffmpeg', 'generate_thumbnail',
                            {'error': {'stage': 'derivative_probe', 'code': 'native_failure', 'message': 'private'}})
        self.assertEqual(str(error), 'ffmpeg.generate_thumbnail.derivative_probe.native_failure')
