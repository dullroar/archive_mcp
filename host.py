"""MCP-19 local coordinator. Trusted host bindings supply all arguments and roots."""
import asyncio
import json
import os
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Literal

from jsonschema import Draft202012Validator
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel, ConfigDict, Field

from intake import digest, identity, locate, plain, require

ALLOWED = {
    'archive': {'capabilities', 'list_members', 'plan_extraction', 'extract', 'verify_extraction'},
    'metadata': {'inspect_file', 'read_metadata', 'read_date_manifest'},
    'vips': {'get_info', 'thumbnail', 'create_contact_sheet', 'compose_overlay', 'image_histogram',
             'capabilities', 'verify_decode', 'recover_preview'},
    'gpx': {'inspect_gpx', 'validate_gpx', 'export_points_csv', 'export_waypoints_csv', 'summarize_gpx', 'summarize_timing'},
    'ffmpeg': {'probe', 'convert_audio'},
    'pandoc': {'pandoc_convert', 'list_pandoc_formats'},
}
READS = {'capabilities', 'inspect_file', 'read_metadata', 'inspect_gpx', 'validate_gpx',
         'summarize_gpx', 'probe', 'get_info', 'list_members', 'verify_extraction', 'list_pandoc_formats'}


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Artifact(Record):
    root: str
    path: str
    media_type: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    producer: str
    occurrence: str
    lifetime: Literal['job', 'retained']

    def verify(self, roots):
        require(self.root in roots, 'unknown_root')
        path = locate(roots[self.root], self.path)
        require(path.stat().st_size == self.size and digest(path) == self.sha256, 'changed')
        return path


class Step(Record):
    id: str = Field(pattern=r'^[a-z0-9_-]{1,64}$')
    depends: list[str]
    server: str
    tool: str
    version: str
    schema_digest: str
    inputs: list[str]
    role: str
    condition: Literal['required', 'if_available'] = 'required'
    retries: int = Field(default=0, ge=0, le=2)


class Manifest(Record):
    version: Literal[1] = 1
    policy_digest: str
    steps: list[Step] = Field(max_length=500)
    artifacts: dict[str, Artifact]


@asynccontextmanager
async def fleet(commands, env, cwd):
    """Only trusted local configuration may define launch commands."""
    async with AsyncExitStack() as stack:
        clients = {}
        for name, (python, server) in commands.items():
            require(name in ALLOWED, 'unknown_server')
            params = StdioServerParameters(command=str(python), args=[str(server)], cwd=str(cwd),
                                          env={**env, 'PYTHONDONTWRITEBYTECODE': '1'})
            streams = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(*streams))
            info = await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            clients[name] = session, tools, info
        yield clients


def contract(clients, server, tool):
    require(tool in ALLOWED.get(server, ()), 'unapproved_tool')
    if server not in clients:
        return 'absent', 'absent'
    _, tools, info = clients[server]
    require(tool in tools, 'missing_tool')
    t = tools[tool]
    return info.serverInfo.version, identity([t.inputSchema, t.outputSchema, info.protocolVersion])


def artifact(roots, root, path, media_type, producer, occurrence, lifetime='job'):
    resolved = locate(roots[root], path)
    return Artifact(root=root, path=path, size=resolved.stat().st_size, sha256=digest(resolved),
                    media_type=media_type, producer=producer, occurrence=occurrence, lifetime=lifetime)


class Host:
    """Serial execution. Callers supply reviewed adapters, never a shell or tool output program."""

    def __init__(self, clients, roots, policy, state):
        self.clients = clients
        self.roots = {k: v.resolve(strict=True) for k, v in roots.items()}
        self.local_policy = policy
        self.policy = identity(policy)
        # Bind all adapters to discovery, including calls after content routing.
        self.snapshot = identity({name: {tool: contract(clients, name, tool)
                                          for tool in sorted(set(tools) & ALLOWED[name])}
                                  for name, (_, tools, _) in clients.items()})
        self.state = state
        self.receipts = {}
        self.cancelled = False
        if state.exists():
            plain(state)
            self.receipts = json.loads(state.read_text(encoding='utf-8'))

    def save(self):
        with tempfile.NamedTemporaryFile(dir=self.state.parent, delete=False, mode='w') as f:
            json.dump(self.receipts, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.state)

    def plan(self, manifest):
        require(manifest.policy_digest == self.policy == identity(self.local_policy), 'policy_changed')
        seen = set()
        for step in manifest.steps:
            require(step.id not in seen and set(step.depends) <= seen, 'dependency')
            require(not step.retries or step.tool in READS, 'non_idempotent')
            if step.server not in self.clients:
                require(step.condition == 'if_available', 'missing_server')
            require(contract(self.clients, step.server, step.tool) == (step.version, step.schema_digest),
                    'contract_changed')
            for ref in step.inputs:
                require(ref in manifest.artifacts or ref in step.depends, 'unknown_reference')
            seen.add(step.id)
        for obj in manifest.artifacts.values():
            obj.verify(self.roots)
        return [step.id for step in manifest.steps]

    def status(self):
        return {k: v['status'] for k, v in self.receipts.items()}

    def cancel(self):
        self.cancelled = True

    def verify(self):
        for receipt in self.receipts.values():
            require(receipt.get('policy') == self.policy and receipt.get('fleet') == self.snapshot, 'stale')
            require(receipt.get('status') in ('verified', 'skipped'), 'incomplete')
            for obj in receipt.get('outputs', []):
                Artifact.model_validate(obj).verify(self.roots)

    async def call(self, server, tool, **args):
        contract(self.clients, server, tool)
        session, tools, _ = self.clients[server]
        desc = tools[tool]
        require(set(args) <= set(desc.inputSchema.get('properties', {})), 'unexpected_input')
        require(Draft202012Validator(desc.inputSchema).is_valid(args), 'schema_mismatch')
        result = await asyncio.wait_for(session.call_tool(tool, args), 60)
        require(not result.isError, f'{server}.{tool}_failed')
        value = result.structuredContent
        if desc.outputSchema:
            require(Draft202012Validator(desc.outputSchema).is_valid(value), 'bad_result')
        if value is None:
            require(len(result.content) == 1, 'bad_result')
            value = json.loads(result.content[0].text)
        require(isinstance(value, dict) and not value.get('error') and value.get('status') != 'error'
                and value.get('ok', True), f'{server}.{tool}_error')
        return value

    async def run(self, manifest, bindings, dry_run=False):
        """Run or resume a validated plan. Stop at a step boundary on cancellation."""
        sequence = self.plan(manifest)
        require(set(sequence) <= bindings.keys(), 'missing_binding')
        if dry_run:
            return sequence
        current = {}
        for step in manifest.steps:
            if self.cancelled:
                break
            dependencies = [current[k] for k in step.depends]
            refs = [manifest.artifacts[k] for k in step.inputs if k in manifest.artifacts]
            for dep in dependencies:
                refs.extend(Artifact.model_validate(a) for a in dep.get('outputs', []))
            for ref in refs:
                ref.verify(self.roots)
            key = identity([self.policy, self.snapshot, step.model_dump(), [r.model_dump() for r in refs], dependencies])
            receipt = self.receipts.get(step.id, {})
            if receipt.get('key') == key and receipt.get('status') == 'verified':
                for obj in receipt['outputs']:
                    Artifact.model_validate(obj).verify(self.roots)
            else:
                receipt = dict(key=key, status='skipped', outputs=[], version=step.version,
                               contract=step.schema_digest, fleet=self.snapshot, policy=self.policy)
                if any(dep['status'] != 'verified' for dep in dependencies):
                    receipt['status'] = 'blocked'
                elif step.server in self.clients:
                    for attempt in range(step.retries + 1):
                        try:
                            outputs = await bindings[step.id](self, step, refs)
                            for obj in outputs:
                                require(obj.producer == step.id, 'wrong_producer')
                                obj.verify(self.roots)
                            receipt.update(status='verified', outputs=[obj.model_dump() for obj in outputs])
                            break
                        except (OSError, ValueError, TimeoutError) as exc:
                            if attempt == step.retries:
                                receipt.update(status='failed', error=type(exc).__name__)
            current[step.id] = self.receipts[step.id] = receipt
            self.save()
        return {k: v['status'] for k, v in current.items()}
