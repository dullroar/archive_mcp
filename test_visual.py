"""MCP-23. Synthetic model-independent embedding handoff and review."""
from fixture import tile
from intake import digest, identity, Rejected
from test_inventory import Scratch
from visual_search import Search, review_page


class Visual(Scratch):
    def test_mcp_23_review(self):
        model = identity('synthetic-model-v1')
        settings = dict(version=1, model_revision='synthetic-v1', model_sha256=model,
                        tokenizer_revision='fixture-v1', width=3, preprocessing='preview-v1',
                        prompts=['landscape', 'scan'], normalization='l2', metric='cosine',
                        threshold=.8, margin=.1, vocabulary_revision='test-v1')
        search = Search(settings, {'landscape': [1, 0, 0], 'scan': [0, 1, 0]})
        tile(self.src / 'thumb.png')
        sha = digest(self.src / 'thumb.png')
        pairs = []
        for sid, values in [('phone', [1, 0, 0]), ('copy', [1, 0, 0]), ('burst', [1, 0, 0]),
                            ('lookalike', [1, 1, 0]), ('scan', [0, 1, 0]), ('video-frame', [0, 0, 1]),
                            ('held', [1, 0, 0])]:
            source = identity('phone' if sid == 'held' else sid)
            row = dict(id=sid, source_sha256=source, sha256=sha, output='thumb.png',
                       warnings=['PARTIAL_PREVIEW_ONLY'] if sid == 'scan' else [])
            emb = dict(source_sha256=source, preview_sha256=sha, model_sha256=model, values=values)
            result = search.add(row, emb)
            pairs.append((result, row))
        self.assertEqual(search.members[identity('phone')], ['phone', 'held'])
        nearest = search.nearest('phone', 3)
        self.assertEqual([n['id'] for n in nearest], ['burst', 'copy', 'held'])
        self.assertEqual([n['same_bytes'] for n in nearest], [False, False, True])
        for sid in ('lookalike', 'scan', 'video-frame'):
            self.assertIsNone(search.rows[sid]['lead'])
        html = review_page(self.src, [(pairs[0], pairs[4])])
        self.assertIn('PARTIAL_PREVIEW_ONLY', html)
        self.assertIn('decisions.json', html)
        self.assertNotIn(str(self.src), html)
        self.assertEqual(digest(self.src / 'thumb.png'), sha)
        with self.assertRaisesRegex(Rejected, 'stale'):
            search.add(dict(row, id='new'), dict(emb, source_sha256='other'))
