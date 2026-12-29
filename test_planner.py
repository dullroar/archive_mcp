import unittest

import planner


class Planning(unittest.TestCase):
    def test_mcp_08(self):
        for day, start, end in [('2020-07-04', '2020-06-01', '2020-07-31'),
                                ('2020-12-26', '2020-12-25', '2020-12-26')]:
            self.assertEqual(planner.assess(day, start, end), 'consistent')
        facts = planner.evidence('2021/Album/2020-12-31 x.jpg')
        self.assertEqual([f['field'] for f in facts], ['filename', 'year_folder'])

    def test_mcp_13_15(self):
        rows = []
        for i, ext in enumerate(('jpg', 'pdf', 'gpx', 'mp4', 'svg')):
            for j, path in enumerate(('Vacation 1972/19720101 IMG_123', 'Vacation 1984/Home movie')):
                rows.append(dict(id=f'{i}-{j}', size=12, sha256=str(i)*64, held=bool(j),
                                 referenced=i == 4, path=f'{path}.{ext}'))
        before = repr(rows)
        results = planner.proposals(rows)
        self.assertEqual(len({r['proposed'] for r in results}), 5)
        self.assertTrue(all(r['review'] and r['aliases'][0]['held'] for r in results))
        self.assertTrue(all('Home movie' in r['proposed'] for r in results))
        self.assertEqual(repr(rows), before)
        self.assertFalse(planner.evidence('HP 1984/Scan 1972.jpg'))
        self.assertEqual(planner.evidence('1999/Vacation 1972/Scan 001.jpg')[0]['position'], 9)
        rows[1]['path'] = '1999/Vacation 1972/Trip.jpg'
        self.assertTrue(planner.proposals(rows)[0]['proposed'].endswith('/1972-01-01 Trip.jpg'))

    def test_mcp_10_14_offsets(self):
        utc = '2021-01-01T00:05:00Z'
        self.assertEqual(planner.local_day(utc, -420)['local_day'], '2020-12-31')
        self.assertTrue(planner.local_day(utc, None)['review'])
        rows = [dict(id=i, raw='2000:01:01', event='2000-01-01', model='test',
                     role='capture', independent_offset_seconds=3600) for i in range(3)]
        self.assertTrue(all('recurring_clock_offset' in r['flags'] for r in planner.date_review(rows, {})))

    def test_mcp_14(self):
        rows = [dict(id=str(y), raw='2001:09:03', event=f'{y}-09-03', role='capture',
                     model='camera', offset='-05:00') for y in (2000, 2001, 2002)]
        rows.append(dict(id='s', raw='1970:01:01', role='import', model='Scanner'))
        results = list(planner.date_review(rows, {'2001': 'confirmed'}))
        self.assertEqual(results[1]['flags'], ['camera_year_cluster'])
        self.assertEqual(results[1]['override'], 'confirmed')
        self.assertEqual(results[3]['flags'], ['zero_or_epoch', 'scanner'])
