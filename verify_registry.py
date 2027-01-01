"""Compare the policy registry with live sibling tool names. No tool calls or user files."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

from host import contract, fleet
from tool_policy import ALLOWED, REGISTRY


def commands(repos, names):
    """Only trusted sibling checkouts and explicitly configured interpreters."""
    result = {}
    for name in sorted(names):
        if name not in ALLOWED:
            raise ValueError('unknown_server')
        home = repos / (name + '_mcp')
        interpreter = home / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
        python = Path(os.environ.get('ORCHESTRATOR_' + name.upper() + '_PYTHON', interpreter))
        if not python.is_absolute() or not home.is_absolute():
            raise ValueError('absolute_command_required')
        result[name] = python, home / 'server.py'
    return result


async def check(repos):
    with tempfile.TemporaryDirectory() as job:
        async with fleet(commands(repos, ALLOWED), {}, Path(job)) as clients:
            live = {(name, tool) for name, (_, tools, _) in clients.items() for tool in tools}
            expected = set(REGISTRY)
            for server, tool in sorted(live & expected):
                contract(clients, server, tool)
            print(len(live), 'discovered;', len(live & expected), 'enabled')
            for label, keys in [('unclassified', live - expected), ('missing', expected - live)]:
                for server, tool in sorted(keys):
                    print(label, server, tool)
            return int(live != expected)


if __name__ == '__main__':
    sys.exit(asyncio.run(check(Path(sys.argv[1]).resolve())))
