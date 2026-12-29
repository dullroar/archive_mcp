"""MCP-08 and MCP-13–15. Local review policy. No files, network, or metadata edits."""
from collections import defaultdict
from datetime import date, datetime, timezone, timedelta
from pathlib import PurePosixPath
import re

YEAR = r'(?:19|20)\d\d'
DAY = re.compile(rf'(?<!\d)({YEAR})[-_]?(\d\d)[-_]?(\d\d)(?!\d)')
GENERIC = re.compile(r'^(?:img|dsc|scan|hp|pxl|vid|track|document|mov|gopr|photo)[ _-]*\d+$', re.I)


def evidence(path):
    p = PurePosixPath(path.replace('\\', '/'))
    result = []
    for depth, label in enumerate([p.stem, *reversed(p.parts[:-1])]):
        field = 'filename' if depth == 0 else 'album' if depth == 1 else 'ancestor'
        for m in DAY.finditer(label):
            try:
                value = date(*map(int, m.groups())).isoformat()
            except ValueError:
                continue
            result.append(dict(field=field, raw=label, position=m.start(), precision='day', value=value))
        year = re.search(rf'(?:^|\s)({YEAR})$', label)
        if depth and year and not re.fullmatch(r'(?:hp|scan(?:ner)?|model|page|img|dsc)\s+\d+', label, re.I):
            result.append(dict(field=field if label != year[1] else 'year_folder', raw=label,
                               position=year.start(1), precision='year', value=year[1], depth=depth))
    return result


def assess(day, album_start, album_end):
    """Compare the whole inclusive event interval, including year boundaries."""
    start, end = date.fromisoformat(album_start), date.fromisoformat(album_end)
    if start > end:
        raise ValueError('invalid_range')
    return 'consistent' if start <= date.fromisoformat(day) <= end else 'review'


def proposals(rows, overrides=None):
    groups = defaultdict(list)
    for row in rows:
        if row['size'] > 0 and row.get('sha256'):
            groups[row['size'], row['sha256']].append(row)
    results = []
    for (size, sha), copies in sorted(groups.items()):
        names = []
        facts = []
        for copy in copies:
            path = copy['path'].replace('\\', '/')
            p = PurePosixPath(path)
            facts.extend(dict(entry, source=copy['id']) for entry in evidence(path))
            label = DAY.sub('', p.stem).strip(' _-')
            specific = bool(label and not GENERIC.fullmatch(label) and not label.isdecimal())
            names.append(dict(id=copy['id'], alias=p.name, held=copy.get('held', False),
                              label=label, specific=specific, extension=p.suffix))
        names.sort(key=lambda n: (not n['specific'], -len(n['label']), n['alias'], n['id']))
        best = names[0]
        dates = {f['value'] for f in facts if f['field'] == 'filename'}
        years = {f['value'][:4] for f in facts if f['field'] == 'album'} | {v[:4] for v in dates}
        conflicts = len({n['label'].casefold() for n in names if n['specific']}) > 1
        prefix = next(iter(dates)) + ' ' if len(dates) == 1 and len(years) <= 1 else ''
        chosen = prefix + best['label'] + best['extension'] if best['specific'] else best['alias']
        results.append(dict(size=size, sha256=sha, aliases=names, name_source=best['id'],
                            proposed=f'{sha}/{chosen}', evidence=facts, override=(overrides or {}).get(sha),
                            review=conflicts or len(years) > 1 or len(dates) > 1
                            or any(c.get('referenced') for c in copies)))
    return results


def local_day(utc, offset_minutes):
    """Use the explicit historical offset for this item. Never infer a time zone from storage."""
    if not utc or offset_minutes is None:
        return {'utc': utc, 'offset_minutes': offset_minutes, 'local_day': None, 'review': True}
    instant = datetime.fromisoformat(utc.replace('Z', '+00:00'))
    if instant.utcoffset() != timedelta(0) or not -840 <= offset_minutes <= 840:
        raise ValueError('invalid_utc_or_offset')
    day = instant.astimezone(timezone(timedelta(minutes=offset_minutes))).date().isoformat()
    return {'utc': utc, 'offset_minutes': offset_minutes, 'local_day': day, 'review': False}


def date_review(rows, overrides):
    """Compare independent event years with reported camera years. Preserve raw tags."""
    rows = list(rows)
    offsets = defaultdict(set)
    years = defaultdict(set)
    for row in rows:
        if row.get('event') and row.get('model') and row['role'] == 'capture':
            years[row['model'], row['raw'][:4]].add(row['event'][:4])
            if row.get('independent_offset_seconds'):
                offsets[row['model'], row['independent_offset_seconds']].add(row['id'])
    for row in rows:
        flags = []
        raw = row['raw']
        if len(offsets[row.get('model'), row.get('independent_offset_seconds')]) >= 3:
            flags.append('recurring_clock_offset')
        if raw.startswith(('0000', '1970:01:01', '1970-01-01')):
            flags.append('zero_or_epoch')
        if 'scan' in (row.get('model') or '').casefold():
            flags.append('scanner')
        if row['role'] == 'capture' and len(years[row.get('model'), raw[:4]]) >= 3:
            flags.append('camera_year_cluster')
        if row['role'] == 'capture' and row.get('event') and row['event'][:4] != raw[:4]:
            flags.append('year_conflict')
        yield dict(row, flags=flags, override=overrides.get(row['id']),
                   confidence='review' if flags else 'unconfirmed')
