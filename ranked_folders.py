"""MCP-57. Private Explorer shortcuts in the trusted local Windows host."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
from tempfile import TemporaryDirectory

import intake
from intake import require
import mcp_fs_policy as fs


def fingerprint(value):
    """Match the metadata server's ranked-folders-v1 identity encoding."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def share_text(share, folder):
    """Optional host-provided existing mapping for this root. Never access it."""
    if share is None:
        return None
    parts = share.split('\\')
    require(len(parts) >= 4 and parts[:2] == ['', ''] and parts[2] != '.'
            and not parts[3].endswith('$'), 'invalid_share')
    for part in parts[2:]:
        intake.component(part)
    return str(PureWindowsPath(share) / folder)


def check_row(root, row):
    name = row['path']
    parts = name.split('/')
    require(0 < len(parts) <= 128 and len(name) <= 4096, 'member_limit')
    for part in parts:
        intake.component(part)
    folder = '/'.join(parts[:-1]) or '.'
    require(row['folder'] == folder and row['arguments'] == '' and
            row['id'] == fingerprint([str(root), name]), 'invalid_target')
    target = root if folder == '.' else intake.locate(root, folder)
    fs.check(target, discover=True)
    info = intake.plain(target)
    require(stat.S_ISDIR(info.st_mode) and info.st_ino and
            row['folder_id'] == fingerprint([info.st_dev, info.st_ino]), 'folder_changed')
    path = target / parts[-1]
    offline = False
    try:
        fs.check(path, discover=True)
    except fs.Denied as exc:
        if exc.code != 'hydration_required':
            raise
        offline = True
    require(row['placeholder'] is offline, 'placeholder_changed')
    if offline:
        # Inspect only the directory record. Do not open a cloud file.
        with os.scandir(target) as entries:
            info = next((e.stat(follow_symlinks=False) for e in entries if e.name == parts[-1]), None)
        require(info is not None, 'missing_entry')
        key = [row['folder_id'], name, info.st_size, info.st_mtime_ns]
    else:
        info = intake.plain(path)
        require(info.st_ino, 'file_identity')
        key = [info.st_dev, info.st_ino]
    require(stat.S_ISREG(info.st_mode) and info.st_size == row['logical_bytes']
            and info.st_mtime_ns == row['modified_ns'] and row['file_id'] == fingerprint(key)
            and row['identity_kind'] == ('snapshot' if offline else 'filesystem'), 'file_changed')
    return target


def preview(root, manifest, sha256, directory, share=None):
    """Use the trusted digest from largest_files, an existing local root and output folder."""
    require(not fs.selection_options()['allow_hydration'], 'no_hydration')
    for path in (root, manifest, directory):
        require(path.is_absolute() and '..' not in path.parts, 'absolute_path')
        fs.locate(path, output=path == directory)
    require(directory.is_dir() and not directory.is_relative_to(root), 'output_directory')
    require(intake.plain(manifest).st_size <= 2 * 1024**2, 'manifest_limit')
    with manifest.open('rb') as source:
        data = source.read(2 * 1024**2 + 1)
    require(len(data) <= 2 * 1024**2 and hashlib.sha256(data).hexdigest() == sha256, 'manifest_changed')
    document = json.loads(data)
    require(document['format'] == 'ranked-folders-v1' and document['root_id'] == fingerprint(str(root))
            and len(document['rows']) <= 100, 'wrong_manifest')
    links = []
    previous = None
    for rank, row in enumerate(document['rows'], 1):
        order = -row['logical_bytes'], row['path']
        require(row['rank'] == rank and (previous is None or previous < order), 'invalid_rank')
        previous = order
        target = check_row(root, row)
        name = f"{rank:03d}-{row['file_id'][:12]}.lnk"
        fs.check(directory / name, output=True)
        require(not os.path.lexists(directory / name), 'collision')
        links.append(dict(name=name, target=str(target), arguments='', rank=rank, file_id=row['file_id'],
                          display_size=row['display_size'], logical_bytes=row['logical_bytes'],
                          unc_text=share_text(share, row['folder'])))
    body = dict(root=str(root), manifest=str(manifest), sha256=sha256, directory=str(directory),
                share=share, coverage=document['coverage'], links=links)
    return dict(body, token=intake.identity(body))


def shell_link(path, target=None):
    """Create or read a Shell link. Never resolve, execute or follow a shortcut."""
    require(os.name == 'nt', 'windows_required')
    import pythoncom
    from win32com.shell import shell
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    file = link.QueryInterface(pythoncom.IID_IPersistFile)
    if target is not None:
        require(not os.path.lexists(path), 'collision')
        link.SetPath(target)
        link.SetArguments('')
        file.Save(str(path), 0)
    else:
        file.Load(str(path))
        return link.GetPath(shell.SLGP_RAWPATH)[0], link.GetArguments()


def apply(plan, token):
    """Regenerate from the approved manifest. Publish only verified links with no replacement."""
    require(token == plan['token'] == intake.identity({k: v for k, v in plan.items() if k != 'token'}),
            'plan_changed')
    directory = Path(plan['directory'])
    args = Path(plan['root']), Path(plan['manifest']), plan['sha256'], directory, plan['share']
    require(preview(*args) == plan, 'stale_plan')
    with TemporaryDirectory(dir=directory) as temp:
        for link in plan['links']:
            stage = Path(temp) / link['name']
            shell_link(stage, link['target'])
            require(shell_link(stage) == (link['target'], ''), 'shortcut_mismatch')
        require(preview(*args) == plan, 'stale_plan')
        for link in plan['links']:
            path = directory / link['name']
            fs.check(path, output=True)
            fs.publish(Path(temp) / path.name, path)
            require(shell_link(path) == (link['target'], ''), 'shortcut_mismatch')
    return dict(verified=len(plan['links']), token=token)
