"""Synthetic photo parts. No live archives or recycling."""
from copy import deepcopy
from hashlib import sha256

from unittest.mock import patch, AsyncMock
from unittest import IsolatedAsyncioTestCase

import mcp_fs_policy as fs
import intake
import photos
from test_inventory import Scratch
from test_zip import package


def facts(data):
    return dict(bytes=len(data), sha256=sha256(data).hexdigest())


class Photos(Scratch):
    def part(self, name, entries):
        (self.src / name).write_bytes(package(entries))
        return self.item(name)

    def test_bursts(self):
        items = [self.part('one.zip', [('A/renamed%d.jpg' % i, bytes([i])) for i in range(1, 9)] +
                           [('B/copy.jpg', bytes([3]))])]
        members = photos.inventory(items)['rows']
        records = [dict(source_id=m['id'], sha256=m['sha256'], bytes=1, group_id='one', format='JPEG',
                        primary={'camera': i in (3, 9)}, favorites={}, picks={}, sequence={'index': i if i < 9 else 3},
                        selection_origins=['camera'], reasons=[], status='ok', capture='same')
                   for i, m in enumerate(members, 1)]
        report, = photos.bursts(records, members)
        self.assertEqual(report['keeper']['occurrences'], [members[i]['id'] for i in (2, 8)])
        self.assertEqual(len({f['sha256'] for f in report['frames']}), 8)
        approval = intake.identity(report)
        proof = photos.burst_proof(report, members[0]['id'], approval)
        event = photos.decision(members[0], 'unit', 'scope', 'burst', approval='selection',
                                keeper=dict(report['keeper'], owner='unit', id='cover', path='keeper', root='test'),
                                proof=proof)
        self.assertEqual(event['proof']['source']['id'], members[0]['id'])
        with self.assertRaisesRegex(intake.Rejected, 'unapproved_burst'):
            photos.burst_proof(report, members[0]['id'], 'stale')
        prior = [dict(report['keeper'], group_id='one')]
        self.assertEqual(photos.bursts(records[::-1], members, prior)[0]['keeper']['sha256'], members[2]['sha256'])
        unnumbered = [dict(r, sequence={}) for r in records]
        self.assertIn('ambiguous_sequence', photos.bursts(unnumbered, members)[0]['reasons'])
        linked = [dict(r, group_fields={'BurstID': 'one', 'CameraBurstID': 'one'}) for r in unnumbered]
        self.assertEqual(photos.bursts(linked, members)[0]['keeper'], report['keeper'])
        records[0]['primary']['camera'] = True
        self.assertIn('conflicting_primary', photos.bursts(records, members, prior)[0]['reasons'])
        for r in records:
            r['primary'] = {}
        self.assertIn('missing_selection', photos.bursts(records, members)[0]['reasons'])
        self.assertIn('missing_keeper', photos.bursts(records[:2], members, prior)[0]['reasons'])
        records[2]['picks'] = {'user': True}
        records[2]['selection_origins'] = ['user']
        for name, kind in [('edited_COVER.jpg', 'edit'), ('collage.jpg', 'collage'), ('loop.gif', 'animation'),
                           ('portrait.jpg', 'effect'), ('LONG_EXPOSURE_ORIGINAL.jpg', 'effect'), ('motion.jpg', 'motion')]:
            row, = photos.bursts(records, [dict(members[0], name=name), *members[1:]])
            self.assertIsNone(row['keeper'])
            self.assertEqual(row['frames'][0]['kind'], kind)
        for r in records[4:8]:
            r.update(group_id='apple', format='HEIC')
        one, two = photos.bursts(records, members)
        self.assertEqual(one['keeper']['sha256'], members[2]['sha256'])
        self.assertIsNone(two['keeper'])
        records[4]['picks'] = {'library': True}
        self.assertIsNotNone(photos.bursts(records, members)[1]['keeper'])
        items.append(self.part('later.zip', [('A/renamed2.jpg.json', b'{"favorited":true}')]))
        later = photos.inventory(items)
        group = photos.bursts(records, later['rows'], prior)[0]
        self.assertIn('other_favorite', group['reasons'])
        self.assertEqual(group['frames'][1]['sidecars'], [later['rows'][-1]['id']])
        self.assertEqual(later, photos.inventory(items))
        with self.assertRaisesRegex(intake.Rejected, 'stale_frame'):
            photos.bursts(records, [dict(members[0], sha256='0'*64), *members[1:]])

    def test_cross_album_replay(self):
        items = [self.part('first.zip', [('A/a.jpg', b'recode1'), ('B/b.jpg', b'recode2'),
                                         ('2025/loser.jpg', b'other'), ('A/same.heic', b'full')])]
        original = photos.inventory(items)
        events = []
        keep = dict(facts(b'full'), owner='unit', root='test', path='old.heic', id='full')
        cover = dict(facts(b'primary'), owner='unit', root='test', path='cover.jpg', id='cover')
        (self.src / 'cover.jpg').write_bytes(b'primary')
        (self.src / 'A').mkdir()
        (self.src / 'A/full.heic').write_bytes(b'full')
        moves = [dict(keep, target_id='full', before=a, after=b) for a, b in
                 [('old.heic', 'new.heic'), ('new.heic', 'A/full.heic')]]
        for row, relation in zip(original['rows'], ['conversion', 'conversion', 'burst', 'equal']):
            dest = cover if relation == 'burst' else keep
            proof = dict(kind=relation, receipt_id='checked', source=row, keeper=dest, source_format='JPEG',
                         keeper_format='HEIC', verified=True, metadata_checked=True,
                         group_id='group', approved=True, distinct_frames=True)
            if relation == 'burst':
                proof['source'] = dict(row, group_id='group', format='JPEG')
                proof['keeper'] = dict(dest, group_id='group', format='JPEG')
            events.append(photos.decision(row, 'unit', 'scope', relation, approval='approved', keeper=dest,
                                          proof=proof if relation != 'equal' else None,
                                          retired=dict(facts(b'other'), path='loser.jpg', root='test',
                                                       receipt_id='confirmed') if relation == 'burst' else None))
        items.append(self.part('again.zip', [('B/back.jpg', b'other')]))
        baseline = photos.inventory(items)
        args = items, baseline['token'], 'unit', 'scope'

        def review(history=events, **options):
            return photos.review_zip(*args, history, moves=moves, **options)

        preview = review()
        self.assertFalse(preview['eligible'])
        verified = review(events + events, expected=preview['snapshot'])
        self.assertTrue(verified['eligible'], verified['reasons'])
        self.assertEqual(len(verified['history']), 4)
        self.assertEqual(verified['totals'], dict(occurrences=5, source_bytes=28, linked_bytes=28, keeper_bytes=11))
        self.assertEqual([link['album'] for link in verified['links']], ['A', 'B', '2025', 'A', 'B'])
        self.assertEqual([link['keeper']['path'] for link in verified['links']],
                         ['A/full.heic', 'A/full.heic', 'cover.jpg', 'A/full.heic', 'cover.jpg'])
        loser = baseline['rows'][-1]
        for option in ('favorites', 'protected'):
            self.assertFalse(review(**{option: [loser]}, expected=preview['snapshot'])['eligible'])
        for action in ('restore', 'pin'):
            changed = events + [photos.decision(loser, 'unit', 'scope', action, approval='override',
                                                 previous=events[2]['decision_id'])]
            self.assertIn(action, review(changed)['reasons'])
            self.assertEqual(len(review(changed)['history']), 5)
        (self.src / 'old.heic').write_bytes(b'edit')
        self.assertIn('restored_or_changed', review()['reasons'])
        (self.src / 'old.heic').unlink()
        (self.src / 'loser.jpg').write_bytes(b'other')
        self.assertIn('restored_or_changed', review()['reasons'])
        (self.src / 'loser.jpg').unlink()
        with patch.object(intake, 'relative_source', side_effect=fs.Denied('hydration_required')):
            self.assertIn('hydration_required', review()['reasons'])
        self.assertIn('stale_move', photos.review_zip(*args, events, moves=moves[::-1])['reasons'])
        (self.src / 'cover.jpg').write_bytes(b'changed')
        self.assertIn('changed_keeper', review()['reasons'])
        (self.src / 'cover.jpg').unlink()
        self.assertIn('missing', review()['reasons'])
        tampered = deepcopy(events)
        tampered[0]['approval'] = 'changed'
        with self.assertRaisesRegex(intake.Rejected, 'changed_history'):
            review(tampered)
        with self.assertRaisesRegex(intake.Rejected, 'relationship'):
            photos.decision(loser, 'unit', 'scope', 'equal', approval='owner', keeper=keep)
        with self.assertRaisesRegex(intake.Rejected, 'unverified_pair'):
            photos.decision(loser, 'unit', 'scope', 'burst', approval='owner', keeper=keep,
                            proof=dict(similarity=1))
        self.assertEqual(list(self.dest.iterdir()), [])


class JoinedEvidence(IsolatedAsyncioTestCase):
    async def test_pair_binding(self):
        pair = dict(left=dict(source_id='a', path='a.heic'), right=dict(source_id='b', path='b.jpg'))
        row = dict(pair_id=intake.identity(['a', 'b']), left=dict(source_id='a', **facts(b'one')),
                   right=dict(source_id='b', **facts(b'two')), status='ok', reasons=['pixel_difference'])
        page = dict(results=[row], next_offset=None, total=1)
        tags = deepcopy(page)
        tags['results'][0]['reasons'] = ['capture_difference']
        host = AsyncMock()
        host.call.side_effect = [tags, page]
        result = (await photos.compare_page(host, [pair]))['results'][0]
        self.assertTrue(result['joined'])
        self.assertEqual(result['reasons'], ['capture_difference', 'pixel_difference'])
        self.assertFalse(result['removal_authorized'])
        row['left'].update(facts(b'new'))
        host.call.side_effect = [tags, page]
        self.assertFalse((await photos.compare_page(host, [pair]))['results'][0]['joined'])
        row['pair_id'] = 'other'
        host.call.side_effect = [tags, page]
        with self.assertRaisesRegex(intake.Rejected, 'changed_pair'):
            await photos.compare_page(host, [pair])
