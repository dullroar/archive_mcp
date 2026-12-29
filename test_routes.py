import unittest
from routes import compare, excluded


class Policy(unittest.TestCase):
    def test_mcp_18_exclusion(self):
        zone = [(1, 1, 2, 2)]
        for track in [[(1, 1)], [(0, 0), (3, 3)], [(0, 1), (1.5, 1.5)]]:
            self.assertTrue(excluded({0: track}, zone))
        self.assertFalse(excluded({0: [(0, 0)], 1: [(3, 3)]}, zone))
        with self.assertRaises(ValueError):
            excluded({}, [(2, 2, 1, 1)])

    def test_mcp_10_repeated_times_are_not_a_join_key(self):
        p, q = (1, 1, 'A', ''), (2, 2, 'A', '')
        result = compare({0: [p, q]}, {0: [p, q]})
        self.assertEqual(result['missing_elevation_pairs'], 2)

    def test_mcp_18_comparison(self):
        p, q = (1, 1, 'A', '3.0'), (2, 2, 'B', '')
        a = {0: [p, q]}
        self.assertEqual(compare(a, a, True)['match'], 'byte_identity')
        self.assertEqual(compare(a, a)['match'], 'identical_samples')
        self.assertEqual(compare(a, {0: [p, q, (3, 3, 'C', '5')]})['match'], 'retained_prefix')
        self.assertEqual(compare(a, {0: [p, (2, 2, 'D', '')]})['match'], 'repeated_visit')
        self.assertEqual(compare(a, {0: [p, (2, 2, '', '')]})['match'], 'ambiguous')
        self.assertEqual(compare(a, {1: [p, q]})['match'], 'ambiguous')
        self.assertEqual(compare(a, a)['missing_elevation_pairs'], 1)
