"""Local Windows host only. Never register retirement as an MCP tool."""
import json
import os
import sys
import time
from pathlib import Path, PureWindowsPath

import mcp_fs_policy as fs
import placement
from intake import identity, plain, require, revision


def preview(root, targets, selection):
    """Selection is an explicit sequence of (target ID, owner, current relative path)."""
    fs.locate(root, roots=[root], output=True)
    require(0 < len(selection) <= 1000, 'selection')
    rows = []
    seen = set()
    for sid, owner, name in selection:
        target = targets[sid]
        require(owner and target['owner'] == owner and target['path'] == name
                and not target.get('protected'), 'scope')
        path = placement.relative(root, name)
        info = plain(path)
        require(info.st_nlink == 1 and info.st_ino and (info.st_dev, info.st_ino) not in seen, 'file_identity')
        seen.add((info.st_dev, info.st_ino))
        version = list(revision(path))
        placement.matches(path, target)
        require(version == list(revision(path)), 'changed')
        size, sha = placement.key(target)
        rows.append(dict(target_id=sid, owner=owner, path=name, bytes=size, sha256=sha, version=version))
    body = dict(root=str(root), items=rows)
    return dict(body, token=identity(body))


def verify_entry(row, path, entries, earliest, latest):
    """Match a unique new Shell record. Never call Delete, Restore or FolderItem.Size."""
    original = PureWindowsPath(path)
    matches = []
    for entry in entries:
        size = entry.get('System.Size')
        stamp = entry.get('deleted')
        if (type(size) is int and 0 <= size < 2**64 and size == row['bytes']
                and type(stamp) in (int, float) and earliest <= stamp <= latest
                and entry.get('name') == original.name
                and PureWindowsPath(entry.get('directory') or '.') == original.parent
                and entry.get('file_id') == row['version'][:2] and entry.get('recovery')):
            matches.append(entry)
    if len(matches) != 1:
        return dict(status='unresolved')
    return dict(status='confirmed', entry=matches[0], item=row)


class WindowsBin:
    """Use the Windows 10+ Shell. Require a recycle operation at PreDeleteItem."""
    def __init__(self):
        require(os.name == 'nt' and sys.getwindowsversion().major >= 10, 'bin_unavailable')
        from win32com.client import Dispatch
        self.folder = Dispatch('Shell.Application').NameSpace(10)
        require(self.folder is not None, 'bin_unavailable')

    def entries(self, path):
        results = []
        items = self.folder.Items()
        require(items.Count <= 100000, 'bin_limit')
        for item in items:
            directory = item.ExtendedProperty('System.Recycle.DeletedFrom')
            if not directory or PureWindowsPath(directory) != path.parent:
                continue
            name = item.ExtendedProperty('System.FileName')
            if name != path.name:
                continue
            stamp = item.ExtendedProperty('System.Recycle.DateDeleted')
            size = item.ExtendedProperty('System.Size')
            recovered = Path(item.Path)
            if not recovered.is_absolute() or recovered.drive != path.drive:
                continue
            try:
                info = plain(recovered)
            except (OSError, ValueError):
                continue
            results.append({'System.Size': size, 'name': name, 'directory': directory,
                            'deleted': stamp.timestamp() if hasattr(stamp, 'timestamp') else None,
                            'file_id': [info.st_dev, info.st_ino], 'recovery': recovered.name})
        return results

    def recycle(self, path, row):
        import pythoncom
        import winerror
        from win32com.server.exception import COMException
        from win32com.shell import shell, shellcon
        from send2trash.win.IFileOperationProgressSink import FileOperationProgressSink

        class RecycleOnly(FileOperationProgressSink):
            def PreDeleteItem(self, flags, item):
                if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE or list(revision(path)) != row['version']:
                    raise COMException(desc='Recycling unavailable or file changed', scode=winerror.E_ABORT)
                return 0

        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL,
                                              shell.IID_IFileOperation)
        # FOFX_RECYCLEONDELETE and FOFX_ADDUNDORECORD. No permanent-delete fallback.
        operation.SetOperationFlags(0x00080000 | 0x20000000 | shellcon.FOFX_EARLYFAILURE |
                                    shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | shellcon.FOF_WANTNUKEWARNING)
        sink = pythoncom.WrapObject(RecycleOnly(), shell.IID_IFileOperationProgressSink)
        operation.DeleteItem(shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem), sink)
        result = operation.PerformOperations()
        require(not result and not operation.GetAnyOperationsAborted(), 'unresolved')


def record(path, body):
    fs.check(path, output=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(body, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    placement._sync(path.parent)


def apply(root, targets, plan, approved_token, journal, *, backend=None):
    """Journal a single attempt per item. Only confirmed results enter the exclusion list."""
    require(approved_token == plan['token'] == identity(dict(root=str(root), items=plan['items']))
            and plan['root'] == str(root), 'plan_changed')
    fs.locate(journal, output=True)
    require(journal.is_dir() and not journal.is_relative_to(root), 'journal_location')
    require(0 < len(plan['items']) <= 1000, 'selection')
    if not any(journal.glob(f'{approved_token}-*.intent')):
        selection = [(row['target_id'], row['owner'], row['path']) for row in plan['items']]
        require(preview(root, targets, selection) == plan, 'changed')
    backend = WindowsBin() if backend is None else backend
    confirmed, unresolved = [], []
    for index, row in enumerate(plan['items']):
        prefix = journal / f'{approved_token}-{index}'
        intent = prefix.with_suffix('.intent')
        receipt = prefix.with_suffix('.json')
        fs.check(intent, output=True)
        fs.check(receipt, output=True)
        if os.path.lexists(intent):
            # A crash may have occurred between the Shell call and its receipt.
            # Never repeat that call, even if a file has appeared at the old name.
            if not receipt.is_file():
                unresolved.append(row['target_id'])
                break
            saved = json.loads(receipt.read_text(encoding='utf8'))
            require(saved['token'] == approved_token and saved['row'] == row, 'journal_mismatch')
            result = saved['result']
        else:
            require(not os.path.lexists(receipt), 'journal_mismatch')
            selection = [(row['target_id'], row['owner'], row['path'])]
            require(preview(root, targets, selection)['items'] == [row], 'changed')
            path = placement.relative(root, row['path'])
            previous = {item['recovery'] for item in backend.entries(path)}
            start = int(time.time())
            record(intent, dict(token=approved_token, row=row, start=start, previous=sorted(previous)))
            require(list(revision(path)) == row['version'], 'changed')
            backend.recycle(path, row)
            entries = [item for item in backend.entries(path) if item['recovery'] not in previous]
            end = time.time()
            result = verify_entry(row, path, entries, start, end)
            result.update(start=start, end=end)
            if os.path.lexists(path):
                result = dict(status='unresolved')
            record(receipt, dict(token=approved_token, row=row, result=result))
        if result['status'] != 'confirmed':
            unresolved.append(row['target_id'])
            break
        confirmed.append(result)
    return dict(exclusions=confirmed, unresolved=unresolved,
                pending=len(plan['items']) - len(confirmed) - len(unresolved))
