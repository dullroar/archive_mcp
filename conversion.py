"""Convert one local archive. Only regular file bytes and names cross formats."""
from contextlib import nullcontext
import bz2
import ctypes
import gzip
import hashlib
import lzma
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unicodedata
import zipfile

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

import archives
import intake
from intake import require
import mcp_fs_policy as fs

if os.name == 'nt':
    os.environ.setdefault('LIBARCHIVE', str(Path(os.environ['SystemRoot']) / 'System32/archiveint.dll'))
try:
    import libarchive
    from libarchive import ffi
    from libarchive.entry import FileType
    NATIVE_ERRORS = (libarchive.ArchiveError,)
except (ImportError, OSError, AttributeError):
    libarchive = None
    NATIVE_ERRORS = ()

READ = {'tar': 'tar', '7z': '7zip', 'cpio': 'cpio', 'rar': 'rar', 'rar5': 'rar5', 'cab': 'cab'}
WRITE = {'tar': 'pax_restricted', '7z': '7zip', 'cpio': 'cpio_newc'}
CODECS = {'gz': gzip, 'bz2': bz2, 'xz': lzma, 'zst': zstd}
MAGIC = {b'\x1f\x8b': 'gz', b'BZh': 'bz2', b'\xfd7zXZ\x00': 'xz', b'\x28\xb5\x2f\xfd': 'zst'}
ALIASES = {'7zip': '7z', 'bzip': 'bz2', 'tgz': 'tar.gz', 'tbz': 'tar.bz2', 'tbz2': 'tar.bz2', 'txz': 'tar.xz',
           'tzst': 'tar.zst', 'gzip': 'gz', 'bzip2': 'bz2', 'zstd': 'zst'}
NOTICE = 'Preserve file bytes, names and empty folders. Discard timestamps, modes, owners, ACLs and comments.'


def available(kind, write=False):
    if libarchive is None or not hasattr(ffi.libarchive, 'archive_entry_is_encrypted'):
        return False
    codec = (WRITE if write else READ)[kind]
    new, free, get = ((ffi.write_new, ffi.write_free, ffi.get_write_format_function) if write else
                      (ffi.read_new, ffi.read_free, ffi.get_read_format_function))
    handle = new()
    try:
        return get(codec)(handle) == 0
    except (ValueError, *NATIVE_ERRORS):
        return False
    finally:
        free(handle)


def formats():
    readers = ['zip'] + [k for k in READ if available(k)]
    writers = ['zip'] + [k for k in WRITE if k in readers and available(k, True)]
    return dict(read=readers, write=writers + ['folder'], compression=list(CODECS),
                examples=[f'{k}.{c}' for k in writers for c in CODECS] + ['folder'],
                aliases=ALIASES, native_version=ffi.version_number() if libarchive else None,
                limits=dict(entries=archives.MAX_ENTRIES, expanded=archives.MAX_EXPANDED,
                            layers=archives.MAX_NESTING),
                policy=NOTICE, single_stream='One regular file only. The destination stem sets its name.',
                usage='convert_archive previews a page. Repeat with the same item, destination, to and token.')


def normalize(value):
    return '.'.join(ALIASES.get(part, part) for part in value.lower().split('.'))


def target(value, name):
    parts = normalize(value).split('.')
    kind = '' if parts[0] in CODECS else parts.pop(0)
    require(value and (not kind or kind in formats()['write']), 'unsupported_target')
    require(len(parts) <= archives.MAX_NESTING and all(p in CODECS for p in parts), 'compression')
    if kind == 'folder':
        require(not parts, 'compression')
    else:
        require(kind or parts, 'unsupported_target')
        require(normalize(name).endswith('.' + normalize(value)), 'destination_suffix')
    return kind, parts


def header(path):
    with path.open('rb') as stream:
        return stream.read(512)


def detect(data):
    for magic, kind in ((b'PK\x03\x04', 'zip'), (b'PK\x05\x06', 'zip'), (b'PK\x06\x06', 'zip'),
                        (b"7z\xbc\xaf\x27\x1c", '7z'), (b'Rar!\x1a\x07\x01', 'rar5'),
                        (b'Rar!\x1a\x07\x00', 'rar'), (b'MSCF', 'cab'),
                        (b'070701', 'cpio'), (b'070702', 'cpio'), (b'070707', 'cpio')):
        if data.startswith(magic):
            return kind
    if data == bytes(512):
        return 'tar'
    try:
        tarfile.TarInfo.frombuf(data, 'utf-8', 'strict')
        return 'tar'
    except (tarfile.HeaderError, UnicodeError, ValueError):
        return ''


def unwrap(path, name, scratch):
    layers, size = [], 0
    while True:
        data = header(path)
        compression = next((c for magic, c in MAGIC.items() if data.startswith(magic)), None)
        if not compression:
            break
        require(len(layers) < archives.MAX_NESTING, 'nesting_limit')
        layers.insert(0, compression)
        inner = scratch / ('layer' + str(len(layers)))
        with CODECS[compression].open(path, 'rb') as reader, inner.open('xb') as out:
            while chunk := reader.read(intake.BLOCK):
                size += len(chunk)
                require(size <= archives.MAX_EXPANDED, 'expanded_limit')
                out.write(chunk)
        path = inner
        stem, _, ext = name.rpartition('.')
        suffix = ALIASES.get(ext.lower(), ext.lower())
        if suffix.split('.')[-1] == compression and stem:
            name = stem + ('.tar' if suffix.startswith('tar.') else '')
    kind = detect(data)
    require(kind or (layers and Path(name).suffix.lower()[1:] not in {*READ, 'zip'}), 'invalid_archive')
    require(kind in ('', 'zip') or available(kind), 'format_unavailable')
    return path, name, kind, layers


def members(path, kind, name):
    if not kind:
        with path.open('rb') as stream:
            yield name, False, path.stat().st_size, iter(lambda: stream.read(intake.BLOCK), b'')
    elif kind == 'zip':
        with path.open('rb') as stream:
            archives.central(stream, {'entries': archives.MAX_ENTRIES})
            with zipfile.ZipFile(stream) as archive:
                for info in archive.infolist():
                    member = archives.safe(info)
                    with archive.open(info) as reader:
                        yield member, info.is_dir(), info.file_size, iter(lambda: reader.read(intake.BLOCK), b'')
    else:
        # Reject warnings as well as errors. A partial header is not a valid name.
        with libarchive.file_reader(str(path), format_name=READ[kind], filter_name='none') as archive:
            handle = archive._pointer
            encrypted = ffi.libarchive.archive_entry_is_encrypted
            encrypted.argtypes = [ctypes.c_void_p]
            encrypted.restype = ctypes.c_int
            while True:
                entry = libarchive.ArchiveEntry(handle)
                rc = ffi.read_next_header2(handle, entry._entry_p)
                if rc == ffi.ARCHIVE_EOF:
                    return
                require(rc == ffi.ARCHIVE_OK, 'invalid_header')
                require(not encrypted(entry._entry_p), 'encrypted')
                require((entry.isdir or entry.isreg) and not entry.islnk, 'link_or_device')
                yield entry.pathname, entry.isdir, entry.size, entry.get_blocks(intake.BLOCK)


def validate(name, directory, seen, parents):
    require(isinstance(name, str), 'invalid_name')
    require(not name.startswith('/'), 'unsafe_path')
    if directory and name in ('.', './'):
        return None
    while name.startswith('./'):
        name = name[2:]
    if directory:
        name = name.removesuffix('/')
    parts = name.split('/')
    require(len(parts) <= 128 and len(name.encode()) <= 2048, 'member_limit')
    prefix = ''
    for i, part in enumerate(parts):
        prefix += ('/' if i else '') + intake.component(part)
        key = unicodedata.normalize('NFC', prefix).casefold()
        if i < len(parts) - 1 or directory:
            require(parents.setdefault(key, prefix) == prefix and seen.get(key, True), 'member_collision')
        else:
            require(key not in parents, 'member_collision')
    require(key not in seen, 'member_collision')
    seen[key] = directory
    return name


def scan(path, kind, name, output, tree=None):
    rows, seen, parents = [], {}, {}
    total = names = 0
    for index, (raw, directory, size, blocks) in enumerate(members(path, kind, name)):
        require(index < archives.MAX_ENTRIES, 'directory_limit')
        require(size is not None and size >= 0 and (not directory or size == 0), 'invalid_size')
        total += size
        require(total <= archives.MAX_EXPANDED, 'expanded_limit')
        if isinstance(raw, str):
            names += len(raw.encode()) * (raw.count('/') + 1)
            require(names <= archives.MAX_DIRECTORY * 8, 'directory_limit')
        member = validate(raw, directory, seen, parents)
        if member is None:
            continue
        fs.check(output / member, output=True)
        if tree:
            local = tree / member
            (local if directory else local.parent).mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        count = 0
        with (local.open('xb') if tree and not directory else nullcontext()) as target_file:
            for block in blocks:
                count += len(block)
                require(count <= size, 'expanded_limit')
                digest.update(block)
                if target_file:
                    require(target_file.write(block) == len(block), 'short_write')
        require(count == size, 'integrity')
        rows.append(dict(name=member, directory=directory, bytes=size,
                         sha256=None if directory else digest.hexdigest()))
    return sorted(rows, key=lambda r: r['name'])


def pack(path, tree, rows, kind):
    if kind == 'zip':
        with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED) as out:
            for row in rows:
                name = row['name']
                if row['directory']:
                    out.mkdir(name + '/')
                else:
                    with (tree / name).open('rb') as src, out.open(name, 'w', force_zip64=True) as dest:
                        shutil.copyfileobj(src, dest, intake.BLOCK)
    else:
        with libarchive.file_writer(str(path), WRITE[kind]) as out:
            for row in rows:
                name = row['name']
                if row['directory']:
                    out.add_file_from_memory(name + '/', 0, (), filetype=FileType.DIRECTORY, permission=0o755)
                else:
                    with (tree / name).open('rb') as src:
                        out.add_file_from_memory(name, row['bytes'], iter(lambda: src.read(intake.BLOCK), b''),
                                                 permission=0o644)


def render(work, output, tree, rows, kind, layers):
    if kind == 'folder':
        for row in rows:
            member = tree / row['name']
            if row['directory']:
                require(member.is_dir(), 'readback')
            else:
                require(intake.digest(member) == row['sha256'], 'readback')
        return tree, None
    if kind:
        stage = work / 'container'
        pack(stage, tree, rows, kind)
    else:
        stage = tree / rows[0]['name']
    for i, codec in enumerate(layers):
        wrapped = work / f'wrapped{i}'
        with stage.open('rb') as src, CODECS[codec].open(wrapped, 'wb') as dst:
            shutil.copyfileobj(src, dst, intake.BLOCK)
        stage = wrapped
    check = work / 'check'
    check.mkdir()
    payload, name, actual, wrappers = unwrap(stage, output.name, check)
    require((actual, wrappers) == (kind, layers), 'readback')
    verified = scan(payload, actual, name, output)
    if not kind:
        verified[0]['name'] = rows[0]['name']
    require(verified == rows, 'readback')
    return stage, intake.digest(stage)


def convert(item, destination, to, token=None):
    require(token is None or len(token) == 64, 'plan_changed')
    root = intake.output()
    output = root / intake.component(destination)
    kind, layers = target(to, destination)
    fs.check(output, output=True)
    require(not os.path.lexists(output), 'collision')
    source = intake.source(item)
    before = intake.revision(source)
    checksum = intake.digest(source)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        tree = work / 'files' if token else None
        if tree:
            tree.mkdir()
        try:
            payload, name, original, codecs = unwrap(source, source.name, work)
            rows = scan(payload, original, name, output, tree)
            if not kind:
                require(len(rows) == 1 and not rows[0]['directory'], 'single_file_required')
            require(before == intake.revision(source), 'changed')
            receipt = dict(destination=destination, to=to, source_sha256=checksum, policy=NOTICE,
                           source_format='.'.join(filter(None, [original, *codecs])),
                           expanded_bytes=sum(r['bytes'] for r in rows), manifest_sha256=intake.identity(rows))
            receipt['token'] = intake.identity(['convert-v1', item, str(source), before, str(output), receipt])
            if token is None:
                return dict(receipt, status='preview', rows=rows)
            require(token == receipt['token'], 'plan_changed')
            stage, result_hash = render(work, output, tree, rows, kind, layers)
        except (lzma.LZMAError, zstd.ZstdError, *NATIVE_ERRORS) as exc:
            raise intake.Rejected('invalid_archive') from exc
        require(intake.source(item) == source and before == intake.revision(source), 'changed')
        require(intake.output() == root, 'root_changed')
        fs.check(output, output=True)
        if kind == 'folder' and os.name == 'nt':
            os.rename(stage, output)
        else:
            fs.publish(stage, output)
        return dict(receipt, status='verified', rows=rows, output=str(output), sha256=result_hash)
