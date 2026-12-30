"""Build a new ZIP from exact authorized files. Never update the input in place."""
import os
from pathlib import Path
import tempfile
import unicodedata
import zipfile

import archives
import intake
import mcp_fs_policy as fs
from intake import require


def create(items, destination, method, expected=None):
    root = intake.output()
    output = root / intake.component(destination)
    require(output.suffix.casefold() == '.zip', 'expected_zip')
    fs.check(output, output=True)
    require(not os.path.lexists(output), 'collision')
    require(0 < len(items) <= 1000 and len({item['id'] for item in items}) == len(items), 'selection')
    rows, keys, sources = [], set(), []
    total = 0
    for item in items:
        name = item['member']
        parts = [intake.component(part) for part in name.split('/')]
        require(len(parts) <= 128 and len(name.encode()) <= 2048, 'member_limit')
        key = unicodedata.normalize('NFC', name).casefold()
        require(not any(k == key or k.startswith(key + '/') or key.startswith(k + '/') for k in keys),
                'member_collision')
        keys.add(key)
        path = intake.source(item)
        require(path.is_file() and path != output, 'expected_file')
        rev = intake.revision(path)
        total += rev[2]
        require(total <= archives.MAX_EXPANDED, 'expanded_limit')
        rows.append(dict(id=item['id'], member=name, bytes=rev[2], sha256=intake.digest(path)))
        require(rev == intake.revision(path), 'changed')
        sources.append((path, rev))
    token = intake.identity(['pack-v1', str(output), method, items, rows,
                             [(str(path), rev) for path, rev in sources]])
    result = dict(token=token, destination=destination, entries=len(rows), expanded_bytes=total)
    if expected is None:
        return dict(result, status='preview')
    require(token == expected, 'plan_changed')
    codec = {'store': zipfile.ZIP_STORED, 'deflate': zipfile.ZIP_DEFLATED}[method]
    with tempfile.TemporaryDirectory(dir=root) as work:
        stage = Path(work) / 'archive.zip'
        with zipfile.ZipFile(stage, 'x', compression=codec, allowZip64=True) as archive:
            for item, row, (path, rev) in zip(items, rows, sources, strict=True):
                require(intake.source(item) == path and intake.revision(path) == rev, 'changed')
                with path.open('rb') as reader, archive.open(row['member'], 'w', force_zip64=True) as writer:
                    remaining = row['bytes']
                    while remaining:
                        data = reader.read(min(intake.BLOCK, remaining))
                        require(data and writer.write(data) == len(data), 'short_write')
                        remaining -= len(data)
                    require(not reader.read(1), 'changed')
                require(intake.revision(path) == rev, 'changed')
        with zipfile.ZipFile(stage) as archive:
            for info, row in zip(archive.infolist(), rows, strict=True):
                require(archives.safe(info) == row['member'] and info.file_size == row['bytes']
                        and archives.consume(archive, info) == row['sha256'], 'readback')
        checksum = intake.digest(stage)
        require(intake.output() == root, 'root_changed')
        fs.check(output, output=True)
        fs.publish(stage, output)
    require(intake.digest(output) == checksum, 'readback')
    return dict(result, status='verified', sha256=checksum)
