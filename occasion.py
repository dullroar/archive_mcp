"""MCP-30 private date and occasion hints. No attendance or identity inference."""
import re
from datetime import date, datetime, timedelta, timezone as tz
from pathlib import PureWindowsPath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from intake import require

ORDER = ('override', 'capture', 'container', 'digitization', 'document')
MAX_RECORDS = 100
DAY = timedelta(days=1)


def calendar(day):
    """Modern US calendar rules plus contextual labels, preserving overlaps."""
    result = []

    def add(label, kind='actual', actual=None):
        result.append(dict(label=label, kind=kind, date=day.isoformat(),
                           actual_date=(actual or day).isoformat()))

    fixed = [(1, 1, "New Year's Day"), (7, 4, 'Independence Day'),
             (11, 11, 'Veterans Day'), (12, 25, 'Christmas')]
    if day.year >= 2021:
        fixed.append((6, 19, 'Juneteenth'))
    for month, number, label in fixed:
        year = day.year + int(month == 1 and day.month == 12)
        if year > 9999:
            continue
        actual = date(year, month, number)
        if day == actual:
            add(label)
        elif day == actual + timedelta(days={5: -1, 6: 1}.get(actual.weekday(), 0)):
            add(label, 'observed', actual)
    for number, name in [(24, 'Christmas Eve'), (26, 'Boxing Day'), (31, "New Year's Eve")]:
        if day.month == 12 and day.day == number:
            add(name)
    if day.weekday() == 0:
        for month, week, label in [(1, 3, 'Martin Luther King Jr. Day'), (2, 3, 'Presidents Day'),
                                   (9, 1, 'Labor Day'), (10, 2, 'Columbus Day')]:
            if day.month == month and (day.day - 1) // 7 + 1 == week:
                add(label)
        if day.month == 5 and day.day >= 25:
            add('Memorial Day')
    first = date(day.year, 11, 1)
    thanksgiving = first + timedelta(days=(3 - first.weekday()) % 7 + 21)
    delta = (day - thanksgiving).days
    if delta == 0:
        add('Thanksgiving')
    elif 1 <= delta <= 3:
        add('Thanksgiving weekend', 'context', thanksgiving)
        if delta == 1:
            add('Black Friday', 'context', thanksgiving)
    return result


def _filename_hints(path):
    name = PureWindowsPath(path).stem.casefold()
    words = re.sub('[^a-z0-9]+', ' ', name)
    labels = [label for term, label in (
        ('christmas', 'Christmas'), ('xmas', 'Christmas'), ('thanksgiving', 'Thanksgiving'),
        ('boxing day', 'Boxing Day'), ('christmas eve', 'Christmas Eve'),
        ('new year s eve', "New Year's Eve"), ('new years eve', "New Year's Eve"),
    ) if term in words]
    dates = []
    for parts in re.findall(r'(?<!\d)(\d{4})[-_]?([01]\d)[-_]?([0-3]\d)(?!\d)', name):
        try:
            dates.append(date(*map(int, parts)).isoformat())
        except ValueError:
            pass
    return dict(labels=sorted(set(labels)), dates=dates)


def _zone(name):
    if name is None:
        return None
    require(isinstance(name, str) and 0 < len(name) <= 128, 'timezone')
    if name in ('Z', 'UTC'):
        return tz.utc
    if re.fullmatch(r'[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00', name):
        require(name != '-00:00', 'timezone')
        return tz(timedelta(hours=int(name[1:3]), minutes=int(name[4:])) * (-1 if name[0] == '-' else 1))
    require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*', name), 'timezone')
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, OSError, ValueError):
        raise ValueError('timezone_unavailable') from None


def _parse(item, offsets, target):
    raw = item['raw']
    require(isinstance(raw, str) and len(raw) <= 128, 'timestamp')
    text = re.sub(r'^(\d{4}):(\d\d):(\d\d)', r'\1-\2-\3', raw)
    if re.fullmatch(r'\d{4}-\d\d-\d\d', text):
        return dict(item, precision='day', local_date=date.fromisoformat(text).isoformat())
    require(re.fullmatch(r'\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?', text),
            'timestamp')
    value = datetime.fromisoformat(text)
    basis = 'embedded' if value.tzinfo else 'floating'
    offset_tag = {'ExifIFD:DateTimeOriginal': 'ExifIFD:OffsetTimeOriginal',
                  'ExifIFD:CreateDate': 'ExifIFD:OffsetTimeDigitized'}.get(item['source'])
    if value.tzinfo is None and offset_tag and offsets.get(offset_tag):
        value = value.replace(tzinfo=_zone(offsets[offset_tag]))
        basis = offset_tag
    elif value.tzinfo is None and item['role'] == 'container':
        value = value.replace(tzinfo=tz.utc)
        basis = 'assumed_container_utc'
    local = value.astimezone(target) if target and value.tzinfo else value
    result = dict(item, precision='timestamp', local_date=local.date().isoformat(),
                  local_time=local.timetz().isoformat(), offset_source=basis)
    if value.tzinfo:
        result.update(utc=value.astimezone(tz.utc).isoformat(), local_time=local.isoformat().split('T')[1])
    return result


def _join(record, row, zone, override, include_place):
    result = dict(source_id=record['source_id'], metadata_status=row['status'],
                  filename_hints=_filename_hints(record['path']), calendar=[], selected=None, warnings=[])
    if row.get('code'):
        result['metadata_code'] = row['code']
    place = row.get('place', {})
    if include_place:
        result['place'] = {k: place[k] for k in ('status', 'geoname_id', 'label', 'country', 'timezone') if k in place}
        if zone is None and place.get('status') == 'approximate' and place.get('timezone'):
            try:
                zone = _zone(place['timezone'])
            except ValueError:
                result['warnings'].append('timezone_unavailable')
    evidence = []
    if 'reason_codes' in row:
        result['reason_codes'] = row['reason_codes']
        result['unavailable_fields'] = row.get('unavailable_fields', {})
    for observation in row.get('observations', []):
        if observation.get('status', 'accepted') != 'accepted':
            result.setdefault('unavailable_observations', []).append(
                {k: observation[k] for k in ('role', 'source', 'code')})
            continue
        if observation['role'] in (*ORDER[1:], 'offset', 'fraction', 'modification'):
            evidence.append({k: observation[k] for k in ('role', 'source', 'raw', 'digits', 'precision')
                             if k in observation})
    result['date_evidence'] = evidence
    if override is not None:
        evidence.insert(0, dict(role='override', source='host_override', raw=override))
    offsets = {x['source']: x['raw'] for x in evidence if x['role'] == 'offset'}
    for role in ORDER:
        values = []
        for item in sorted((v for v in evidence if v['role'] == role), key=lambda x: x['source']):
            try:
                values.append(_parse(item, offsets, zone))
            except (ValueError, OverflowError):
                require(role != 'override', 'invalid_override')
                result['warnings'].append('invalid_' + role)
        if values:
            if len({v['local_date'] for v in values}) > 1:
                result['warnings'].append('conflicting_dates')
            result['selected'] = values[0]
            result['calendar'] = calendar(date.fromisoformat(values[0]['local_date']))
            break
    return result


async def review(host, records, *, timezone=None, overrides=None, include_place=False):
    """Read 1–100 exact source records. Preserve their order, IDs and independent hints."""
    require(isinstance(records, list) and 1 <= len(records) <= MAX_RECORDS, 'records')
    require(type(include_place) is bool, 'include_place')
    ids = set()
    for item in records:
        require(isinstance(item, dict) and {'source_id', 'path'} <= item.keys() <= {'source_id', 'path', 'root_id'},
                'record')
        require(all(isinstance(v, str) and 0 < len(v) <= 1024 for v in item.values()), 'record')
        require(len(item['source_id']) <= 128 and item['source_id'] not in ids, 'source_id')
        ids.add(item['source_id'])
    if overrides is None:
        overrides = {}
    require(isinstance(overrides, dict) and overrides.keys() <= ids and
            all(isinstance(v, str) for v in overrides.values()), 'overrides')
    zone = _zone(timezone)
    results = []
    for start in range(0, len(records), 10):
        batch = records[start:start + 10]
        response = await host.call('metadata', 'read_date_manifest', records=batch, include_place=include_place)
        rows = response.get('results')
        require(isinstance(rows, list) and len(rows) == len(batch), 'manifest_count')
        by_id = {row['source_id']: row for row in rows}
        require(set(by_id) == {item['source_id'] for item in batch}, 'manifest_ids')
        for item in batch:
            key = item['source_id']
            results.append(_join(item, by_id[key], zone, overrides.get(key), include_place))
    return {'results': results}


async def landmarks(host, references, candidates, *, radius_m=750, window_seconds=300):
    """Review one bounded selection without exporting positions or creating placement actions."""
    require(isinstance(references, list) and 1 <= len(references) <= 10 and
            isinstance(candidates, list) and 1 <= len(candidates) <= 25, 'records')
    require(type(radius_m) is int and 1 <= radius_m <= 50000 and
            type(window_seconds) is int and 0 <= window_seconds <= 86400, 'bounds')
    ids = []
    for item in references + candidates:
        require(isinstance(item, dict) and {'source_id', 'path'} <= item.keys() <=
                {'source_id', 'path', 'root_id', 'camera_id', 'stale_position'}, 'record')
        sid = item['source_id']
        require(isinstance(sid, str) and 0 < len(sid) <= 128 and sid not in ids, 'source_id')
        ids.append(sid)
    data = await host.call('metadata', 'search_landmarks', references=references, candidates=candidates,
                           radius_m=radius_m, window_seconds=window_seconds)
    ref_ids, candidate_ids = ids[:len(references)], ids[len(references):]
    # Never forward server payloads wholesale. Bind every comparison to the supplied occurrences.
    results, refs = [], []
    for field, expected, output in [('references', ref_ids, refs), ('results', candidate_ids, results)]:
        rows = data.get(field)
        require(isinstance(rows, list) and len(rows) == len(expected), 'manifest_count')
        for row, sid in zip(rows, expected, strict=True):
            require(isinstance(row, dict) and row.get('source_id') == sid, 'manifest_ids')
            entry = dict(source_id=sid)
            for name in ('position_status', 'time_status'):
                code = row.get(name)
                require(isinstance(code, str) and re.fullmatch('[a-z][a-z_0-9]{0,63}', code), 'status')
                entry[name] = code
            output.append(entry)
            if field == 'references':
                continue
            for name in ('nearest_reference_id', 'time_reference_id'):
                require(name in row and (row[name] is None or row[name] in ref_ids), 'reference_id')
                entry[name] = row[name]
            for name in ('within_radius', 'within_window', 'repeated_position'):
                require(type(row.get(name)) is bool, 'flag')
                entry[name] = row[name]
            band, delta = row.get('distance_band'), row.get('time_delta_seconds')
            require(band in (None, 'le_25m', 'le_100m', 'le_250m', 'le_500m', 'le_750m',
                             'le_1000m', 'le_5000m', 'gt_5000m') and
                    (band is None) == (entry['nearest_reference_id'] is None) and
                    (band is not None or not entry['within_radius']), 'distance')
            require((delta is None or type(delta) in (int, float) and abs(delta) < 4e11) and
                    (delta is None) == (entry['time_reference_id'] is None) and
                    entry['within_window'] == (delta is not None and abs(delta) <= window_seconds), 'time')
            entry.update(distance_band=band, time_delta_seconds=delta)
    unknown = [r['source_id'] for r in results if r['position_status'] not in ('ok', 'no_reference')]
    require(data.get('unknown_position') == unknown, 'unknown_position')
    coverage = {}
    for name, rows in [('references', refs), ('candidates', results)]:
        coverage[name] = len(rows)
        coverage['located_' + name] = sum(r['position_status'] in ('ok', 'no_reference') for r in rows)
        coverage['timed_' + name] = sum(r['time_status'] in ('ok', 'floating', 'no_reference', 'incompatible_clock')
                                        for r in rows)
    require(data.get('coverage') == coverage, 'coverage')
    return dict(references=refs, results=results, coverage=coverage, unknown_position=unknown)
