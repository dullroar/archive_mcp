"""Isolated read-only scanner. Only the parent selects the authorized input."""
import ctypes
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import sys
import tarfile

import archives
import conversion
import intake
from intake import require
import mcp_fs_policy as fs

MEMORY = 768 << 20
MAX_REPORT = 56 << 20


def confine():
    if os.name != 'nt':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        return None
    import win32api
    import win32job
    job = win32job.CreateJobObject(None, 'archive-' + os.urandom(16).hex())
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits['ProcessMemoryLimit'] = MEMORY
    win32job.SetInformationJobObject(job, kind, limits)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    return job


def xz_chunks(path, limit, report):
    """Never pass an untrusted dictionary size to the unbounded LZMAFile reader."""
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 << 20)
    size = 0
    with path.open('rb') as stream:
        while not decoder.eof:
            data = stream.read(65536) if decoder.needs_input else b''
            require(data or not decoder.needs_input, 'truncated')
            chunk = decoder.decompress(data, max_length=intake.BLOCK)
            size += len(chunk)
            report['decoded_bytes'] = size
            require(size <= limit, 'expanded_limit')
            if chunk:
                yield chunk
        padding = decoder.unused_data
        require(len(padding) % 4 == 0 and not any(padding) and not stream.read(1), 'trailing_stream')


class Stream:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.buffer = bytearray()

    def read(self, n):
        require(0 <= n <= 8 << 20, 'read_limit')
        while len(self.buffer) < n:
            block = next(self.chunks, None)
            if block is None:
                break
            self.buffer.extend(block)
        result = bytes(self.buffer[:n])
        del self.buffer[:n]
        return result


def stamp(seconds, precision='seconds'):
    if seconds is None:
        return None
    return dict(epoch_seconds=seconds, zone='UTC', precision=precision)


def txz(path, report, limit):
    stream = Stream(xz_chunks(path, limit, report))
    first = stream.read(512)
    if conversion.detect(first) != 'tar':
        report['format'] = 'xz'
        while stream.read(intake.BLOCK):
            pass
        raise intake.Rejected('standalone_xz')
    stream.buffer[:0] = first
    with tarfile.open(fileobj=stream, mode='r|', encoding='utf8', errors='strict') as archive:
        for info in archive:
            kind = ('file' if info.isfile() else 'directory' if info.isdir() else
                    'link' if info.issym() or info.islnk() else 'special')
            precision = 'fractional seconds' if 'mtime' in info.pax_headers else 'seconds'

            def blocks():
                with archive.extractfile(info) as reader:
                    while chunk := reader.read(intake.BLOCK):
                        yield chunk

            yield info.name, kind, info.size, stamp(info.mtime, precision), False, blocks
        # Drain through the XZ checksum, including buffered bytes after TAR end markers.
        end = archive.fileobj.tell()
        while chunk := archive.fileobj.read(65536):
            require(not any(chunk), 'trailing_data')
        require(archive.fileobj.tell() >= archive.offset + 1024 and end >= archive.offset, 'truncated')


def seven(path):
    require(conversion.available('7z'), 'format_unavailable')
    lib, ffi = conversion.libarchive, conversion.ffi
    encrypted = ffi.libarchive.archive_entry_is_encrypted
    encrypted.argtypes = [ctypes.c_void_p]
    encrypted.restype = ctypes.c_int
    with lib.file_reader(str(path), format_name='7zip', filter_name='none') as archive:
        while True:
            entry = lib.ArchiveEntry(archive._pointer)
            rc = ffi.read_next_header2(archive._pointer, entry._entry_p)
            if rc == ffi.ARCHIVE_EOF:
                return
            require(rc == ffi.ARCHIVE_OK, 'invalid_header')
            kind = ('link' if entry.islnk or entry.issym else 'directory' if entry.isdir else
                    'file' if entry.isreg else 'special')
            seconds = ffi.entry_mtime(entry._entry_p) if ffi.entry_mtime_is_set(entry._entry_p) else None
            yield (entry.pathname, kind, entry.size, stamp(seconds), bool(encrypted(entry._entry_p)),
                   lambda: entry.get_blocks(intake.BLOCK))


def scan(request):
    path, item = Path(request['path']), request['item']
    hashing = request['hashes']
    report = dict(id=item['id'], format='unknown', compression=None, bytes=None, sha256=None, entries=0,
                  expanded=0, rejected=0, complete=False, reasons=[], content_verified=False)
    rows = []
    seen, parents, originals = {}, {}, set()
    size = 0

    def record(row, timestamp, hashed, checksum=None):
        nonlocal size
        name = row['name']
        issues = []
        if row['status'] != 'ok':
            issues.append(row['status'])
        if name in originals:
            issues.append('duplicate_name')
        originals.add(name)
        try:
            safe = conversion.validate(name, row['kind'] == 'directory', seen, parents)
        except intake.Rejected as exc:
            safe = None
            issues.append(str(exc))
        if row['status'] != 'ok':
            safe = None
        if row['kind'] in ('link', 'special'):
            issues.append(row['kind'])
            safe = None
        if hashed:
            checksum = dict(algorithm='sha256', value=row['sha256'])
        row.update(ordinal=row['index'], safe_path=safe, issues=issues, modified=timestamp,
                   checksum=checksum, bytes_read_for_hash=hashed)
        size += len(json.dumps(row)) + 2
        require(size <= request['report_limit'], 'report_limit')
        rows.append(row)
        for problem in issues:
            if problem not in report['reasons']:
                report['reasons'].append(problem)

    try:
        require(intake.source(item) == path, 'source_changed')
        fs.check(path, discover=True)
        report['bytes'] = path.stat().st_size
        require(report['bytes'] <= intake.MAX_BYTES, 'file_limit')
        data = conversion.header(path)
        kind = conversion.detect(data)
        if data.startswith(b'\xfd7zXZ\x00'):
            kind = 'tar.xz'
        report.update(format=kind or 'unknown', compression='xz' if kind == 'tar.xz' else None)
        split = re.search(r'\.(?:7z|zip|txz|tar\.xz)\.\d+$|\.z\d{2}$', path.name, re.I)
        if kind != 'zip' or split:
            report['sha256'] = intake.digest(path)
        require(not split and not data.startswith(b'PK\x07\x08'), 'split_volume')
        if kind == 'zip':
            result = archives.visit(item, 'hash' if hashing else 'list',
                                    budget={'entries': request['entries'], 'bytes': request['expanded']})
            report.update(format=result['format'], sha256=result['sha256'], compression='per_member')
            for row in result['rows']:
                row['kind'] = ('link_or_device' if row['status'] == 'link_or_device' else
                               'directory' if row['directory'] else 'file')
                report['expanded'] += row['size']
                record(row, dict(parts=row['timestamp'], precision='2 seconds', zone=None),
                       'sha256' in row, dict(algorithm='crc32', value=row['crc32']))
        else:
            require(kind in ('7z', 'tar.xz'), 'unsupported_format')
            source = seven(path) if kind == '7z' else txz(path, report, request['expanded'])
            for i, (name, entry_type, length, modified, encrypted, blocks) in enumerate(source):
                require(i < request['entries'], 'entry_limit')
                require(isinstance(name, str) and len(name.encode()) <= 2048, 'invalid_name')
                require(length is not None and length >= 0, 'unknown_size')
                require(entry_type != 'directory' or not length, 'invalid_directory')
                report['expanded'] += length
                require(report['expanded'] <= request['expanded'], 'expanded_limit')
                row = dict(id=intake.identity([item, report['sha256'], [i]]), source_id=item['id'],
                           outer_sha256=report['sha256'], index=i, format=kind, name=name, kind=entry_type,
                           directory=entry_type == 'directory', size=length, compressed=None,
                           sha256=None, status='encrypted_member' if encrypted else 'ok')
                hashed = hashing and entry_type == 'file' and not encrypted
                if hashed:
                    h, count = hashlib.sha256(), 0
                    for block in blocks():
                        count += len(block)
                        require(count <= length, 'expanded_limit')
                        h.update(block)
                    require(count == length, 'truncated')
                    row['sha256'] = h.hexdigest()
                record(row, modified, hashed)
        report['complete'] = not report['reasons']
        report['content_verified'] = report['complete'] and hashing
    except intake.Rejected as exc:
        report['reasons'].append(str(exc))
    except conversion.NATIVE_ERRORS as exc:
        message = str(exc).lower()
        code = ('encrypted_header' if 'encrypt' in message or 'passphrase' in message else
                'truncated' if 'truncat' in message else 'invalid_archive')
        report['reasons'].append(code)
    except (tarfile.TarError, lzma.LZMAError, OSError, ValueError, *archives.ZIP_ERRORS):
        report['reasons'].append('corrupt_or_truncated')
    if report['format'] == 'zip' and not report['sha256']:
        # Keep the identity of an invalid ZIP even when the directory parser failed.
        report['sha256'] = intake.digest(path)
    report.update(entries=len(rows), rejected=sum(bool(row['issues']) for row in rows))
    return dict(archive=report, rows=rows)


if __name__ == '__main__':
    guard = confine()
    request = json.load(sys.stdin)
    with fs.scope(**request['options']):
        print(json.dumps(scan(request), allow_nan=False))
