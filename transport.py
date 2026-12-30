"""Local MCP child lifecycle. Keep the process handle for startup diagnostics."""
import asyncio
import os
import re
from contextlib import asynccontextmanager

import anyio
from mcp import types
from mcp.shared.message import SessionMessage

_SYSTEM = set("""SYSTEMROOT SYSTEMDRIVE WINDIR COMSPEC PATHEXT PATH USERPROFILE
HOMEDRIVE HOMEPATH TEMP TMP TMPDIR APPDATA LOCALAPPDATA HOME USER LANG LC_ALL
WSL_INTEROP WSL_DISTRO_NAME MCP_WSL_WINDOWS_PYTHON""".split())
_PREFIX = {'archive': 'ARCHIVE_', 'metadata': 'METADATA_', 'vips': 'VIPS_MCP_',
           'mbox': 'MBOX_MCP_', 'gpx': 'GPX_MCP_', 'pandoc': 'PANDOC_MCP_', 'ffmpeg': 'FFMPEG_MCP_'}


def environment(name, common=None, additions=None):
    """Filter even a caller-supplied copy of os.environ. Additions are trusted host data."""
    prefix = _PREFIX[name]
    result = {}
    for mapping in (os.environ, common or {}):
        for key, value in mapping.items():
            upper = key.upper()
            if upper in _SYSTEM or upper.startswith(prefix) and upper.endswith((
                    '_ROOT', '_ROOTS', '_GEONAMES_FILE')):
                result[upper] = value
    for key, value in (additions or {}).items():
        if not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', key) or key.upper().startswith(
                ('UV_', 'PYTHON', 'VIRTUAL_ENV', 'CONDA_', 'LD_PRELOAD', 'DYLD_')):
            raise ValueError('unsafe_environment')
        result[key] = value
    return dict(result, PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1', PYTHONUTF8='1')


class StartupError(RuntimeError):
    def __init__(self, name, python, code):
        self.server, self.interpreter, self.exit_code = name, str(python), code
        display = f'0x{code & 0xffffffff:08X}' if isinstance(code, int) and abs(code) > 255 else str(code)
        super().__init__(f'{name} startup failed, exit={display}')


@asynccontextmanager
async def process_streams(name, python, server, cwd, env):
    """The SDK stdio context hides exit status. Keep SDK sessions and message types."""
    try:
        proc = await asyncio.create_subprocess_exec(
            str(python), str(server), cwd=cwd, env=env, limit=4 * 1024**2,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError as exc:
        raise StartupError(name, python, f'launch_errno_{exc.errno}') from None
    incoming, read = anyio.create_memory_object_stream(1)
    write, outgoing = anyio.create_memory_object_stream(1)

    async def receive():
        async with incoming:
            while line := await proc.stdout.readline():
                try:
                    msg = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                except ValueError:
                    return
                await incoming.send(SessionMessage(msg))

    async def send():
        async with outgoing:
            async for message in outgoing:
                data = message.message.model_dump_json(by_alias=True, exclude_unset=True)
                proc.stdin.write((data + '\n').encode())
                await proc.stdin.drain()

    tasks = [asyncio.create_task(fn()) for fn in (receive, send)]
    try:
        yield read, write, proc
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await read.aclose()
        await write.aclose()
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
            await proc.communicate()
