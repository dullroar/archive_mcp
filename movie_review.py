"""MCP-70. Read-only movie evidence for the private intake host."""

from pathlib import Path

import mcp_fs_policy as fs
from host import Artifact, ToolFailure
from intake import Rejected, identity, locate, require, revision


def _job(source, fields):
    require(isinstance(source, Artifact) and Path(source.path).suffix.lower() in {'.mov', '.mp4'},
            'movie_source')
    require(isinstance(fields, list) and 1 <= len(fields) <= 8
            and all(isinstance(field, str) and field for field in fields)
            and len(fields) == len(set(fields)), 'movie_fields')
    return identity([source.model_dump(), sorted(fields)])


def legacy_hold(source, fields, tool):
    """Import only a known size failure from the pre-MCP-70 reader."""
    limits = {'read_metadata': ('field_source_limit', 64 << 20),
              'preserve_metadata': ('record_source_limit', 1 << 30),
              'verify_metadata_record': ('record_source_limit', 1 << 30)}
    job = _job(source, fields)
    require(tool in limits and source.size > limits[tool][1], 'not_size_blocked')
    return dict(job=job, status='hold', keep_original=True, reason=limits[tool][0],
                limit=limits[tool][1])


def plan(source, fields, capabilities, *, previous=None):
    """Filter a private queue using one native capabilities response, without opening any files."""
    job = _job(source, fields)
    result = dict(job=job, keep_original=True, status='hold')
    if previous is not None:
        require(isinstance(previous, dict) and previous.get('job') == job, 'different_job')
        if previous.get('status') != 'hold' or previous.get('reason') not in (
                'movie_evidence_unavailable', 'unsupported_selection', 'field_source_limit',
                'record_source_limit', 'header_limit', 'box_limit'):
            return dict(result, status='skipped', reason='no_relevant_change')
    caps = capabilities.get('movie_metadata') if isinstance(capabilities, dict) else None
    if not isinstance(caps, dict) or type(caps.get('version')) is not int or caps['version'] != 1:
        return dict(result, reason='movie_evidence_unavailable')
    if not (caps.get('hydration') is False and caps.get('in_band') == 'not_scanned'
            and caps.get('timed_metadata') == 'detect_only'
            and isinstance(caps.get('formats'), list) and isinstance(caps.get('fields'), list)
            and all(type(caps.get(key)) is int and caps[key] > 0
                    for key in ('field_source_bytes', 'record_source_bytes', 'header_bytes', 'boxes'))):
        return dict(result, reason='invalid_capability')
    kind = Path(source.path).suffix[1:].upper()
    if kind not in caps['formats'] or not all(field in caps['fields'] for field in fields):
        return dict(result, reason='unsupported_selection')
    limits = dict(field_source_limit=caps['field_source_bytes'], record_source_limit=caps['record_source_bytes'],
                  header_limit=caps['header_bytes'], box_limit=caps['boxes'])
    for reason in ('field_source_limit', 'record_source_limit'):
        if source.size > limits[reason]:
            return dict(result, reason=reason, limit=limits[reason])
    if previous is not None:
        reason = previous.get('reason')
        affected = reason in ('unsupported_selection', 'movie_evidence_unavailable')
        if reason in limits:
            old = previous.get('limit')
            affected = type(old) is int and 0 < old < limits[reason]
            if reason in ('field_source_limit', 'record_source_limit'):
                affected = affected and source.size > old
        if not affected:
            return dict(result, status='skipped', reason='no_relevant_change')
    return dict(result, status='ready')


def _local(host, ref, grants):
    require(isinstance(ref, Artifact) and ref.root in host.roots, 'unknown_artifact')
    root = host.roots[ref.root]
    fs.locate(ref.path, roots=[root], discover=True)
    path = locate(root, ref.path)
    fs.locate(path, roots=grants['input_roots'], discover=True)
    require(path.is_file() and path.stat().st_size == ref.size, 'changed')
    return path, revision(path)


def _coverage(row, source, caps):
    require(row.get('status') == 'ok' and row.get('format') == Path(source.path).suffix[1:].upper()
            and type(row.get('source_bytes')) is int and row['source_bytes'] == source.size
            and row.get('source_sha256') == source.sha256, 'source_mismatch')
    movie = row.get('movie')
    if isinstance(movie, dict) and movie.get('timed_metadata') == 'detected':
        raise Rejected('timed_metadata')
    if isinstance(movie, dict) and isinstance(movie.get('issues'), list) and 'unknown_box' in movie['issues']:
        raise Rejected('unknown_box')
    require(isinstance(movie, dict) and movie.get('in_band') == 'not_scanned'
            and movie.get('timed_metadata') == 'not_detected' and movie.get('issues') == []
            and all(type(movie.get(k)) is int and 0 < movie[k] <= caps[k] for k in ('header_bytes', 'boxes')),
            'incomplete_coverage')
    return movie


async def review(host, source, record, fields, *, previous=None):
    """Verify a pre-existing private record. Never create it, replace a source or approve removal."""
    job = _job(source, fields)
    hold = dict(job=job, status='hold', keep_original=True)
    try:
        require(not host.cancelled, 'cancelled')
        capabilities = await host.call('metadata', 'capabilities')
        decision = plan(source, fields, capabilities, previous=previous)
        if decision['status'] != 'ready':
            return decision
        caps = capabilities['movie_metadata']
        require(isinstance(record, Artifact) and record.path.endswith('.metadata.json'), 'record_required')
        grants = await host._grants('metadata')
        original, before = _local(host, source, grants)
        sidecar, saved = _local(host, record, grants)
        require(not host.cancelled, 'cancelled')
        read = await host.call('metadata', 'read_metadata', path=str(original), fields=fields)
        movie = _coverage(read, source, caps)
        require(type(movie.get('rotation_degrees')) in (int, float)
                and movie['rotation_degrees'] in (0, 90, 180, 270), 'unverified_rotation')
        rows = read.get('fields')
        require(isinstance(rows, dict) and set(rows) == set(fields), 'incomplete_fields')
        for name in fields:
            row = rows[name]
            require(isinstance(row, dict) and 'error' not in row, 'incomplete_fields')
            state = row.get('status')
            if state in ('missing', 'conflicting', 'incomplete', 'unsupported'):
                return dict(hold, reason=state + '_field', field=name)
            observations = row.get('observations')
            require(state == 'present' and 'coverage_issue' not in row
                    and isinstance(observations, list) and 1 <= len(observations) <= 16
                    and all(isinstance(item, dict) and item.get('field') == name
                            and item.get('status') == 'present' and 'error' not in item
                            and (item.get('present') is True if name in ('location', 'device_identifier')
                                 else item.get('value') not in (None, '', [])) for item in observations),
                    'incomplete_fields')
            if len({identity(item.get('value')) for item in observations}) > 1:
                return dict(hold, reason='conflicting_field', field=name)
        require(not host.cancelled, 'cancelled')
        proof = await host.call('metadata', 'verify_metadata_record', source=str(original), record=str(sidecar))
        verified = _coverage(proof, source, caps)
        require(proof.get('verified') is True and proof.get('record_sha256') == record.sha256
                and type(proof.get('record_bytes')) is int and proof['record_bytes'] == record.size
                and proof.get('raw_bytes') == movie['header_bytes']
                and verified == {k: v for k, v in movie.items() if k != 'rotation_degrees'}, 'record_mismatch')
        for ref, path, start in ((record, sidecar, saved), (source, original, before)):
            require(not host.cancelled, 'cancelled')
            require(_local(host, ref, grants) == (path, start) and ref.verify(host.roots) == path, 'changed')
        return dict(hold, status='headers_verified', source_bytes=source.size, source_sha256=source.sha256,
                    record_sha256=record.sha256, rotation_degrees=movie['rotation_degrees'],
                    field_evidence=identity(rows), timed_metadata='not_detected', in_band='not_scanned')
    except ToolFailure as exc:
        if exc.tool in ('read_metadata', 'verify_metadata_record') and exc.reason in ('header_limit', 'box_limit'):
            key = 'header_bytes' if exc.reason == 'header_limit' else 'boxes'
            return dict(hold, reason=exc.reason, limit=caps[key])
        return dict(hold, reason=exc.reason or exc.code)
    except Rejected as exc:
        return dict(hold, reason=str(exc))
    except (OSError, fs.Denied):
        return dict(hold, reason='unverifiable')
