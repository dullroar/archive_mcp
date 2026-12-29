"""MCP-30 private calendar and metadata join using synthetic records only."""
from datetime import date
from unittest import IsolatedAsyncioTestCase

from occasion import calendar, review


def capture(raw, source='ExifIFD:DateTimeOriginal'):
    return {'role': 'capture', 'raw': raw, 'source': source}


class FakeHost:
    def __init__(self, rows):
        self.rows = rows
        self.sizes = []

    async def call(self, server, tool, *, records, include_place):
        assert (server, tool) == ('metadata', 'read_date_manifest')
        self.sizes.append(len(records))
        values = []
        for record in reversed(records):
            key = record['source_id']
            row = dict(status='ok', source_id=key, observations=self.rows.get(key, []))
            if include_place:
                row['place'] = {'status': 'approximate', 'geoname_id': '101', 'label': 'Sample City',
                                'timezone': '-07:00', 'latitude': 12, 'longitude': 31}
            values.append(row)
        return {'results': values}


class Occasions(IsolatedAsyncioTestCase):
    def test_calendar_overlaps(self):
        def labels(iso):
            return {(item['label'], item['kind']) for item in calendar(date.fromisoformat(iso))}

        self.assertEqual(labels('2021-12-24'), {('Christmas Eve', 'actual'), ('Christmas', 'observed')})
        self.assertEqual(labels('2021-12-31'), {("New Year's Eve", 'actual'), ("New Year's Day", 'observed')})
        self.assertEqual(labels('2022-12-26'), {('Boxing Day', 'actual'), ('Christmas', 'observed')})
        self.assertEqual(labels('2022-12-25'), {('Christmas', 'actual')})
        self.assertEqual(labels('2024-11-28'), {('Thanksgiving', 'actual')})
        for iso in ('2024-11-29', '2024-11-30', '2024-12-01'):
            self.assertIn(('Thanksgiving weekend', 'context'), labels(iso))
        self.assertFalse(labels('2024-12-02'))

    async def test_midnight_precedence_day_only_and_independent_hints(self):
        host = FakeHost({
            'utc': [dict(role='container', raw='2022:12:26 00:05:00', source='QuickTime:CreateDate')],
            'captured': [
                dict(role='digitization', raw='2023:01:01 00:00:00', source='ExifIFD:CreateDate'),
                capture('2021:12:24 23:59:59'),
                dict(role='offset', raw='-07:00', source='ExifIFD:OffsetTimeOriginal'),
            ],
            'card': [dict(role='modification', raw='2024:12:25 01:00:00', source='IFD0:ModifyDate')],
            'manual': [capture('2021-12-24T12:00:00Z')],
        })
        records = [
            {'source_id': 'utc', 'path': 'movie.mp4'},
            {'source_id': 'captured', 'path': '20211226.jpg'},
            {'source_id': 'card', 'path': 'undated_Christmas_card.jpg'},
            {'source_id': 'manual', 'path': 'pic.jpg'},
        ]
        response = await review(host, records, include_place=True, overrides={'manual': '2023-12-26'})
        utc, captured, card, manual = response['results']
        self.assertEqual([r['source_id'] for r in response['results']], [r['source_id'] for r in records])
        self.assertEqual(utc['selected']['local_date'], '2022-12-25')
        self.assertEqual(utc['selected']['offset_source'], 'assumed_container_utc')
        self.assertEqual(utc['place']['label'], 'Sample City')
        self.assertFalse(any(key in str(response).lower() for key in ('latitude', 'longitude', 'attendance')))
        self.assertEqual(captured['selected']['utc'], '2021-12-25T06:59:59+00:00')
        self.assertEqual(captured['selected']['local_date'], '2021-12-24')
        self.assertEqual(captured['date_evidence'][-1]['raw'], '-07:00')
        self.assertEqual(captured['filename_hints']['dates'], ['2021-12-26'])
        self.assertIsNone(card['selected'])
        self.assertEqual(card['filename_hints']['labels'], ['Christmas'])
        self.assertFalse(card['calendar'])
        self.assertEqual(manual['selected']['role'], 'override')
        self.assertEqual(manual['selected']['precision'], 'day')
        self.assertNotIn('local_time', manual['selected'])
        self.assertEqual(manual['calendar'][0]['label'], 'Boxing Day')

    async def test_batches_reject_duplicate_ids_and_bad_overrides(self):
        host = FakeHost({'0': [capture('2024-01-01T01:00:00Z')]})
        records = [{'path': 'image.jpg', 'source_id': str(i)} for i in range(11)]
        rows = (await review(host, records, timezone='-07:00'))['results']
        self.assertEqual(host.sizes, [10, 1])
        self.assertEqual(rows[0]['selected']['local_date'], '2023-12-31')
        self.assertNotIn('place', rows[0])
        for invalid, overrides in [(records * 2, {}), (records, {'other': '2020-01-01'}),
                                   (records, {'0': '2024-02-31'}), (records * 10, {})]:
            with self.assertRaises(ValueError):
                await review(host, invalid, overrides=overrides)
