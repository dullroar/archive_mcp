"""MCP-03. Inventory trusted checkout commands over stdio in empty roots."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def inspect(repo, scratch):
    python = repo / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
    env = {'PYTHONDONTWRITEBYTECODE': '1'}
    for prefix in ['VIPS_MCP', 'FFMPEG_MCP', 'METADATA', 'GPX_MCP', 'MBOX_MCP']:
        for direction in ['INPUT', 'OUTPUT']:
            env[f'{prefix}_{direction}_ROOT' + ('S' if prefix in ('GPX_MCP', 'MBOX_MCP') else '')] = scratch
    params = StdioServerParameters(command=str(python), args=[str(repo / 'server.py')], cwd=scratch, env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        info = await client.initialize()
        tools = {t.name: {'input': t.input_schema, 'output': t.output_schema, 'description': t.description}
                 for t in (await client.list_tools()).tools}
        version = None
        if 'version' in tools:
            result = await client.call_tool('version', {})
            version = result.content[0].text
        print(repo.name, info.server_info.version, version, len(tools), *tools, flush=True)
        return {'protocol': info.protocol_version, 'implementation': info.server_info.version,
                'version': version, 'tools': tools}


async def main(root, output):
    peers = ('metadata', 'gpx', 'ffmpeg', 'vips', 'pandoc', 'mbox')
    catalog = {}
    with tempfile.TemporaryDirectory() as scratch:
        for name in peers:
            try:
                catalog[name] = await asyncio.wait_for(inspect(root / (name + '_mcp'), scratch), 35)
            except Exception as exc:
                print(name, repr(exc), file=sys.stderr)
    output.write_text(json.dumps(catalog, indent=2), encoding='utf-8')
    return int(len(catalog) != len(peers))


if __name__ == '__main__':
    sys.exit(asyncio.run(main(*map(Path, sys.argv[1:]))))
