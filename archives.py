"""Bounded ZIP/ZIP64 inspection. Never extract through archive-supplied paths."""
import hashlib
import io
import json
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from collections import defaultdict
from pathlib import PurePosixPath

from intake import BLOCK, Rejected, component, digest, identity, require, revision, source

MAX_ENTRIES = 50000
MAX_EXPANDED = 64 * 1024**3
MAX_NESTED = 256 * 1024**2
MAX_NESTING = 3
MAX_DIRECTORY = 32 * 1024**2
ZIP_ERRORS = (zipfile.BadZipFile, EOFError, zlib.error, struct.error, RuntimeError, NotImplementedError)
PACKAGES = {'.docx', '.xlsx', '.pptx', '.odt', '.ods', '.odp', '.epub', '.apk', '.jar', '.kmz', '.xps', '.pages', '.docm', '.xlsm', '.pptm'}


def zip64_trailer_size():
    """Probe the decoder with an empty ZIP64, independent of untrusted input.

    Older CPython builds report the ordinary end record location and subtract
    the two fixed ZIP64 structures inside ZipFile. New builds already report
    the ZIP64 record location. Check the actual behavior, including backports.
    """
    records = (struct.pack('<4sQ2H2I4Q', zipfile.stringEndArchive64, 44, 45, 45, 0, 0, 0, 0, 0, 0)
               + struct.pack('<4sIQI', zipfile.stringEndArchive64Locator, 0, 0, 1))
    end = zipfile._EndRecData(io.BytesIO(records + zipfile.stringEndArchive + bytes(18)))
    require(end and end[0] == zipfile.stringEndArchive64, 'unsupported_decoder')
    size = end[zipfile._ECD_LOCATION]
    require(size in (0, len(records)), 'unsupported_decoder')
    return size


ZIP64_TRAILER = zip64_trailer_size()


def central(stream, budget):
    # Check directory bounds before ZipFile allocates one ZipInfo per entry.
    end = zipfile._EndRecData(stream)
    require(end is not None, 'invalid_zip')
    _, disk, start, count, total, size, offset, *_ = end
    require(not disk and not start and count == total, 'split_volume')
    require(size <= MAX_DIRECTORY and total <= budget['entries'], 'directory_limit')
    # ZipFile can infer a different start for concatenated inputs. Do not
    # preflight one directory and let the decoder allocate from another.
    trailer = ZIP64_TRAILER if end[0] == zipfile.stringEndArchive64 else 0
    require(offset + size + trailer == end[zipfile._ECD_LOCATION], 'unsupported_layout')
    stream.seek(offset)
    remaining = size
    for _ in range(total):
        header = stream.read(46)
        require(header.startswith(b'PK\x01\x02') and len(header) == 46, 'invalid_directory')
        name, extra, comment, volume = struct.unpack_from('<HHHH', header, 28)
        require(not volume and name <= 2048, 'unsupported_entry')
        remaining -= 46 + name + extra + comment
        require(remaining >= 0, 'invalid_directory')
        stream.seek(name + extra + comment, 1)
    require(remaining == 0, 'invalid_directory')
    budget['entries'] -= total
    return 'zip64' if end[0] == b'PK\x06\x06' else 'zip'


def safe(info, *, album_suffix=None):
    require(info.orig_filename == info.filename, 'unsafe_path')
    name = info.filename.removesuffix('/')
    parts = name.split('/')
    if album_suffix is not None:
        # Validate the album stem only. The original name stays in the receipt.
        # Never pass this stem or the original path to the filesystem.
        require(album_suffix in (' ', '.') and not info.is_dir() and len(parts) == 4
                and parts[:2] == ['Takeout', 'Google Photos']
                and parts[2].endswith(album_suffix) and len(parts[2].encode()) <= 240, 'unsafe_path')
        parts[2] = parts[2].rstrip(album_suffix)
    for part in parts:
        component(part)
    mode = info.external_attr >> 16
    require(stat.S_IFMT(mode) in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
            and not info.external_attr & 0x400, 'link_or_device')
    require(not info.flag_bits & (1 | 64), 'encrypted')
    require(len(name.split('/')) <= 128, 'member_depth_limit')
    require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), 'unsupported_method')
    require(not info.is_dir() or not info.file_size, 'invalid_directory')
    return name


def consume(zf, info, sink=None):
    """Read an ordinal, never a name. Check both size and CRC."""
    sha, crc, size = hashlib.sha256(), 0, 0
    with zf.open(info) as stream:
        while data := stream.read(BLOCK):
            size += len(data)
            require(size <= info.file_size, 'expanded_limit')
            sha.update(data)
            crc = zlib.crc32(data, crc)
            if sink is not None:
                require(sink.write(data) == len(data), 'short_write')
    require(size == info.file_size and crc == info.CRC, 'integrity')
    return sha.hexdigest()


def visit(item, mode='list', callback=None, deep=False, budget=None, *, album_suffixes=None):
    """Inspect independent parts. Route mode never reports unrelated member names."""
    path = source(item)
    stamp = revision(path)
    outer = digest(path)
    if budget is None:
        budget = {'entries': MAX_ENTRIES, 'bytes': MAX_EXPANDED}
    rows = []

    def scan(stream, chain):
        kind = central(stream, budget)
        with zipfile.ZipFile(stream) as zf:
            for index, info in enumerate(zf.infolist()):
                indexes = [c['index'] for c in chain] + [index]
                row = dict(id=identity([item, outer, indexes]), source_id=item['id'],
                           outer_sha256=outer, chain=chain, index=index, format=kind,
                           name=info.orig_filename, size=info.file_size, crc32=f'{info.CRC:08x}',
                           compressed=info.compress_size, unix_mode=info.external_attr >> 16,
                           timestamp=list(info.date_time), directory=info.is_dir(), status='ok')
                if mode != 'routes':
                    row.update(root=item.get('root', 'default'), path=item['path'])
                try:
                    ending = album_suffixes.get(row['id']) if album_suffixes else None
                    name = safe(info, album_suffix=ending)
                    if ending is not None:
                        row['recovery_reason'] = ('takeout_album_trailing_period' if ending == '.'
                                                  else 'takeout_album_trailing_space')
                except Rejected as exc:
                    if mode == 'routes':
                        raise
                    row['status'] = str(exc)
                    rows.append(row)
                    continue
                suffix = PurePosixPath(name).suffix.lower()
                if mode in ('albums', 'photos') and suffix == '.json' and info.file_size > BLOCK:
                    row['status'] = 'sidecar_limit'
                if suffix in PACKAGES:
                    row['package'] = suffix[1:]
                nested = deep and suffix in {'.zip', '.kmz'} and not info.is_dir()
                selected = mode != 'routes' or suffix in {'.gpx', '.kml'}
                if not nested and not selected:
                    continue
                budget['bytes'] -= info.file_size
                require(budget['bytes'] >= 0, 'expanded_limit')
                if nested:
                    require(len(chain) < MAX_NESTING and info.file_size <= MAX_NESTED, 'nesting_limit')
                    with tempfile.SpooledTemporaryFile(max_size=8 * BLOCK) as scratch:
                        row['sha256'] = consume(zf, info, scratch)
                        scratch.seek(0)
                        link = {k: row[k] for k in ('index', 'name', 'sha256')}
                        scan(scratch, chain + [link])
                if selected:
                    if callback:
                        callback(row, zf, info)
                    elif (mode in ('hash', 'routes') or (mode == 'photos' and suffix != '.json')) and not nested:
                        row['sha256'] = consume(zf, info)
                        if ending is not None:
                            row['crc32_verified'] = True
                    elif mode in ('albums', 'photos') and suffix == '.json' and info.file_size <= BLOCK:
                        with tempfile.SpooledTemporaryFile(max_size=BLOCK) as scratch:
                            row['sha256'] = consume(zf, info, scratch)
                            scratch.seek(0)
                            try:
                                obj = json.load(scratch)
                                if isinstance(obj, dict):
                                    if 'favorited' in obj or 'favorite' in obj:
                                        flags = [obj[k] for k in ('favorite', 'favorited') if k in obj]
                                        if not all(type(v) is bool and v == flags[0] for v in flags):
                                            row['status'] = 'invalid_favorite'
                                        else:
                                            row['favorite'] = flags[0]
                                    title = obj.get('title')
                                    require(not isinstance(title, str) or len(title) <= 1024, 'sidecar_title_limit')
                                    row['title'] = title if isinstance(title, str) else None
                            except (ValueError, RecursionError):
                                row['status'] = 'invalid_sidecar'
                    rows.append(row)
        return kind

    with path.open('rb') as stream:
        kind = scan(stream, [])
    require(stamp == revision(path), 'changed')
    return {'format': kind, 'sha256': outer, 'rows': rows}


def associations(rows):
    """Preserve raw directory spellings. Candidate links never merge occurrences."""
    media = defaultdict(list)
    sidecars = []
    for row in rows:
        if row['status'] != 'ok' or row['directory']:
            continue
        member = PurePosixPath(row['name'])
        row['album'] = str(member.parent)
        if member.suffix.lower() == '.json':
            sidecars.append(row)
        else:
            media[member.name.casefold()].append(row)
    remaining = 100000
    for row in sidecars:
        member = PurePosixPath(row['name'])
        if member.name == 'metadata.json':
            row['album_title'] = row.get('title')
            continue
        base = re.sub(r'(?:\.supplemental-metadata)?(?:\(\d+\))?\.json$', '', member.name, flags=re.I)
        names = {base.casefold(), (row.get('title') or '').casefold()}
        count = sum(len(media[name]) for name in names)
        remaining -= count
        require(remaining >= 0 and count <= 4096, 'association_limit')
        matches = [m for name in sorted(names) for m in media[name]]
        row['candidates'] = [m['id'] for m in matches]
        row['review'] = len(matches) != 1 or matches[0]['album'] != row['album']
    return rows
