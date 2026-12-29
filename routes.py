"""MCP-18 local policy over GPX server point exports. Never return coordinates."""
import csv
import math
from collections import defaultdict


def samples(points, waypoints):
    lines = defaultdict(list)
    for file in (points, waypoints):
        with file.open(encoding='utf-8-sig', newline='') as stream:
            for row in csv.DictReader(stream):
                key = ((row['object_kind'], row['object_index'], row['segment_index'])
                       if 'object_kind' in row else ('waypoint', row['waypoint_index'], '0'))
                lat, lon = float(row['lat']), float(row['lon'])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError('bad_location')
                lines[key].append((lat, lon, row['time_utc'], row['elevation_m']))
    return lines


def intersects(a, b, zone):
    """Closed axis-aligned test rectangle. Fail closed across the antimeridian."""
    if abs(a[1] - b[1]) > 180:
        return True
    lo, hi = 0., 1.
    for start, end, lower, upper in zip(a[:2], b[:2], zone[:2], zone[2:]):
        if start == end:
            if not lower <= start <= upper:
                return False
            continue
        left, right = sorted(((lower - start) / (end - start), (upper - start) / (end - start)))
        lo, hi = max(left, lo), min(right, hi)
    return lo <= hi


def excluded(lines, zones):
    for zone in zones:
        if (len(zone) != 4 or not all(map(math.isfinite, zone))
                or not -90 <= zone[0] <= zone[2] <= 90 or not -180 <= zone[1] <= zone[3] <= 180):
            raise ValueError('invalid_local_policy')
        for line in lines.values():
            for i, point in enumerate(line):
                if intersects(line[max(i-1, 0)], point, zone):
                    return True
    return False


def compare(a, b, same_bytes=False):
    pairs = [(x, y) for key in a.keys() & b.keys() for x, y in zip(a[key], b[key])]
    present = [(float(x[3]), float(y[3])) for x, y in pairs if x[3] and y[3]]
    result = {'missing_elevation_pairs': len(pairs) - len(present), 'precision_m': 0.01,
              'max_elevation_delta_m': max((abs(x - y) for x, y in present), default=None)}
    match = 'ambiguous'
    if same_bytes:
        match = 'byte_identity'
    elif a.keys() == b.keys() and pairs and all(x[2] and y[2] for x, y in pairs):
        if all(x[:3] == y[:3] for x, y in pairs):
            if all(len(a[k]) == len(b[k]) for k in a):
                match = 'identical_samples'
            elif all(len(a[k]) <= len(b[k]) for k in a):
                match = 'retained_prefix'
        elif all(x[:2] == y[:2] for x, y in pairs):
            match = 'repeated_visit'
    return dict(result, match=match)
