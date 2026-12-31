"""MCP-19 local coordinator. Trusted host bindings supply all arguments and roots."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Literal

from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.types import PaginatedRequestParams
from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs
from transport import environment, process_streams, StartupError
from intake import Rejected, digest, identity, locate, plain, require

ALLOWED = {
    'archive': {'capabilities', 'list_members', 'plan_extraction', 'extract', 'verify_files', 'index_blogger_page', 'verify_extraction'},
    'metadata': {'capabilities', 'inspect_file', 'read_metadata', 'read_date_manifest', 'search_landmarks'},
    'vips': {'review_images', 'crop_image', 'preflight_publish', 'get_info', 'thumbnail', 'create_contact_sheet', 'compose_overlay', 'image_histogram',
             'capabilities', 'verify_decode', 'recover_preview'},
    'gpx': {'inspect_gpx', 'validate_gpx', 'export_points_csv', 'export_waypoints_csv', 'summarize_gpx', 'summarize_timing'},
    'ffmpeg': {'probe', 'convert_audio', 'generate_thumbnail'},
    'mbox': {'capabilities', 'inspect_mbox', 'export_metadata_csv', 'export_eml'},
    'pandoc': {'pandoc_convert', 'list_pandoc_formats'},
}
ALLOWED['archive'].update({'inventory', 'inspect_manifest', 'inspect_archive', 'create_zip',
                           'list_archive_formats', 'convert_archive', 'cache_extraction_plan', 'run_extraction_job'})
ALLOWED['metadata'].update({'read_burst_manifest', 'compare_photo_metadata', 'largest_files', 'query_sqlite', 'audit_metadata', 'inspect_container',
                            'read_document_attributes', 'compare_metadata', 'write_metadata', 'copy_metadata',
                            'export_metadata_csv', 'apply_metadata_manifest'})
ALLOWED['gpx'].update({'write_gpx', 'export_summary_csv', 'export_segment_csv', 'export_elevation_profile'})
ALLOWED['vips'].update({'compare_renderings', 'convert_image', 'prepare_image_batch', 'make_tiled_tiff'})
ALLOWED['ffmpeg'].update({'convert_video', 'extract_audio', 'remux_video', 'trim_media'})
ALLOWED['mbox'].update({'inspect_eml', 'export_attachment'})
for allowed in ALLOWED.values():
    allowed.add('list_roots')
READS = {'read_burst_manifest', 'compare_photo_metadata', 'compare_renderings',
         'list_archive_formats', 'inspect_eml', 'query_sqlite', 'audit_metadata', 'inspect_container', 'read_document_attributes',
         'compare_metadata', 'inventory', 'inspect_manifest', 'inspect_archive', 'inspect_mbox', 'search_landmarks', 'list_roots', 'read_date_manifest', 'capabilities', 'inspect_file', 'read_metadata', 'inspect_gpx', 'validate_gpx',
         'summarize_gpx', 'probe', 'get_info', 'list_members', 'verify_files', 'index_blogger_page', 'verify_extraction', 'list_pandoc_formats'}


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Frame(Record):
    requested_seconds: float = Field(ge=0, le=1800)
    actual_seconds: float = Field(ge=0, le=1800)
    width: int = Field(ge=1, le=1280)
    height: int = Field(ge=1, le=1280)


class Artifact(Record):
    root: str
    path: str
    media_type: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    producer: str
    occurrence: str
    lifetime: Literal['job', 'retained']
    frame: Frame | None = None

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


class Fleet(dict):
    """Live clients with a separate, shareable launch report."""
    def __init__(self):
        super().__init__()
        self.diagnostics = {}


def _revision(server, cwd):
    """Identify a trusted checkout or fall back to the entry file alone."""
    script = (Path(cwd) / server).resolve()
    entry = digest(script)

    def git(*args):
        return subprocess.run(['git', '-C', str(script.parent), *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                              timeout=3, env=environment('archive')).stdout.strip()
    try:
        git('ls-files', '--error-unmatch', '--', script.name)
        commit = git('rev-parse', '--verify', 'HEAD').decode('ascii')
        if re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', commit):
            dirty = bool(git('status', '--porcelain', '--untracked-files=normal'))
            return dict(revision=commit, revision_status='dirty' if dirty else 'clean', entry_sha256=entry)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return dict(revision=None, revision_status='unavailable', entry_sha256=entry)


async def _tools(session):
    tools, seen = {}, set()
    page = await session.list_tools()
    while True:
        for tool in page.tools:
            require(tool.name not in tools and len(tools) < 512 and
                    re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', tool.name), 'invalid_discovery')
            tools[tool.name] = tool
        cursor = page.next_cursor
        if cursor is None:
            return tools
        require(cursor not in seen and len(seen) < 32, 'invalid_discovery')
        seen.add(cursor)
        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))


def _diagnostics(name, tools, info, revision, bound):
    schemas = {key: [tool.input_schema, tool.output_schema] for key, tool in tools.items()}
    fingerprint = identity([info.protocol_version, info.server_info.version, schemas])
    approved = ALLOWED[name]
    result = dict(revision, contract_fingerprint=fingerprint, available=sorted(tools),
                  host_enabled=sorted(approved.intersection(tools)),
                  server_missing=sorted(approved.difference(tools)),
                  client_discovery='unknown')
    if bound is not None:
        require(isinstance(bound, (list, set, tuple, frozenset)) and
                all(isinstance(t, str) for t in bound), 'invalid_client_tools')
        missing = sorted(tools.keys() - set(bound))
        result.update(client_missing=missing, client_discovery='mismatch' if missing or
                      set(bound) - tools.keys() else 'current')
    return result


@asynccontextmanager
async def fleet(commands, env, cwd, *, per_server=None, timeout=30, client_tools=None, pins=None):
    """Launch trusted host commands with isolated environments and bounded discovery."""
    clients = Fleet()
    require(set(pins or {}) <= commands.keys(), 'unknown_pin')
    require(set(client_tools or {}) <= commands.keys(), 'unknown_client')
    failure = None
    async with AsyncExitStack() as stack:
        for name, (python, server) in commands.items():
            alias = name
            if name == 'file_metadata':
                name = 'metadata'
            require(name in ALLOWED and name not in clients, 'unknown_or_duplicate_server')
            try:
                revision = _revision(server, cwd)
            except (OSError, ValueError):
                failure = StartupError(name, python, 'entry_unavailable')
                break
            if pins and alias in pins and (revision['revision_status'] != 'clean'
                                           or revision['revision'] != pins[alias]):
                failure = Rejected('server_revision_mismatch')
                break
            child_env = environment(name, env, (per_server or {}).get(alias))
            proc = None
            try:
                read, write, proc = await stack.enter_async_context(
                    process_streams(name, python, server, cwd, child_env))
                session = await stack.enter_async_context(ClientSession(read, write))
                async with asyncio.timeout(timeout):
                    info = await session.initialize()
                    tools = await _tools(session)
                require(revision == _revision(server, cwd), 'server_changed')
                clients.diagnostics[name] = _diagnostics(name, tools, info, revision,
                                                         (client_tools or {}).get(alias))
            except Rejected as exc:
                failure = exc
                break
            except StartupError as exc:
                failure = exc
                break
            except Exception as exc:
                try:
                    code = await asyncio.wait_for(proc.wait(), 0.5)
                except TimeoutError:
                    code = 'timeout' if isinstance(exc, TimeoutError) else 'still_running'
                failure = StartupError(name, python, code)
                break
            clients[name] = session, tools, info
        if failure is None:
            yield clients
    if failure is not None:
        raise failure from None


class ToolFailure(Rejected):
    """A structured code is safe for receipts. Raw diagnostics stay out of them."""
    def __init__(self, server, tool, value):
        error = value.get('error')
        code = value.get('code') or (error.get('code') if isinstance(error, dict) else error)
        if not isinstance(code, str) or not re.fullmatch('[a-z][a-z0-9_]{0,63}', code):
            code = 'tool_failed'
        self.server, self.tool, self.code = server, tool, code
        stage = error.get('stage') if isinstance(error, dict) else None
        if tool == 'generate_thumbnail' and stage in ('source_probe', 'seek', 'encode', 'derivative_probe', 'publish'):
            code = f'{stage}.{code}'
        super().__init__(f'{server}.{tool}.{code}')


def contract(clients, server, tool):
    require(tool in ALLOWED.get(server, ()), 'unapproved_tool')
    if server not in clients:
        return 'absent', 'absent'
    _, tools, info = clients[server]
    require(tool in tools, 'missing_tool')
    t = tools[tool]
    return info.server_info.version, identity([t.input_schema, t.output_schema, info.protocol_version])


def artifact(roots, root, path, media_type, producer, occurrence, lifetime='job'):
    resolved = locate(roots[root], path)
    return Artifact(root=root, path=path, size=resolved.stat().st_size, sha256=digest(resolved),
                    media_type=media_type, producer=producer, occurrence=occurrence, lifetime=lifetime)


class Host:
    """Serial execution. Callers supply reviewed adapters, never a shell or tool output program."""

    def __init__(self, clients, roots, policy, state):
        self.clients = clients
        self.diagnostics = getattr(clients, 'diagnostics', {})
        self.roots = {}
        for alias, root in roots.items():
            root = Path(root)
            require(root.is_absolute() and '..' not in root.parts, 'invalid_root')
            fs.locate(root, roots=[root], discover=True)
            require(root.is_dir() and root.resolve(strict=True) == root, 'invalid_root')
            self.roots[alias] = root
        self.local_policy = policy
        self.policy = identity(policy)
        # Bind all adapters to discovery, including calls after content routing.
        contracts = {name: {tool: contract(clients, name, tool)
                            for tool in sorted(set(tools) & ALLOWED[name])}
                     for name, (_, tools, _) in clients.items()}
        launches = {k: [d['revision'], d['revision_status'], d['entry_sha256'], d['contract_fingerprint']]
                    for k, d in self.diagnostics.items()}
        self.snapshot = identity([sorted((k, str(v)) for k, v in self.roots.items()), contracts, launches])
        self.state = state
        self.receipts = {}
        self.cancelled = False
        if state.exists():
            plain(state)
            self.receipts = json.loads(state.read_text(encoding='utf-8'))

    async def preflight(self, source, derivative, *, files, servers, reserve=0, batches=None):
        """Validate a handoff before building steps. Each server reads source or staged copies."""
        require(source in self.roots and derivative in self.roots, 'unknown_root')
        src, dst = self.roots[source], self.roots[derivative]
        require(not src.is_relative_to(dst) and not dst.is_relative_to(src), 'overlap')
        require(len(files) <= 10000 and 0 <= reserve and servers, 'selection')
        for raw in files:
            require(isinstance(raw, str) and raw and not Path(raw).is_absolute()
                    and '..' not in Path(raw).parts, 'unsafe_path')
        fs.check(src, discover=True)
        fs.check(dst, output=True)
        require(src.is_dir() and dst.is_dir(), 'missing_root')
        size = 0
        seen = set()
        for name in files:
            require(name not in seen, 'duplicate_source')
            seen.add(name)
            fs.locate(name, roots=[src], discover=True)
            try:
                path = locate(src, name)
            except FileNotFoundError:
                raise Rejected('missing_source') from None
            require(path.is_file(), 'missing_source')
            size += path.stat().st_size
        limits, staging, bindings = {}, [], {}
        for server in servers:
            grant = await self.call(server, 'list_roots')
            def permitted(path, key):
                return any(path.is_relative_to(Path(p)) for p in grant[key])
            require(permitted(dst, 'output_roots'), 'derivative_denied')
            if not permitted(src, 'input_roots'):
                require(permitted(dst, 'input_roots'), 'staging_denied')
                staging.append(server)
            bindings[server] = dict(input_root=str(dst if server in staging else src), output_root=str(dst))
            if server in ('metadata', 'archive', 'vips', 'mbox'):
                caps = await self.call(server, 'capabilities')
                limits[server] = (caps['limits']['files'] if server == 'vips' else
                                  caps['date_records'] if server == 'metadata' else caps['inputs'])
        require(set(batches or {}) <= limits.keys(), 'unknown_limit')
        for server, count in (batches or {}).items():
            require(0 < count <= limits[server], 'batch_limit')
        required = reserve + (size if staging else 0)
        require(shutil.disk_usage(dst).free >= required, 'disk_full')
        with tempfile.TemporaryDirectory(dir=dst) as scratch:
            probe = Path(scratch) / 'probe'
            with probe.open('xb') as stream:
                stream.write(b'check')
                stream.flush()
                os.fsync(stream.fileno())
            require(probe.read_bytes() == b'check', 'staging_denied')
        return dict(source=source, derivative=derivative, stage_for=staging, bindings=bindings,
                    required_bytes=required, limits=limits, count=len(files))

    async def stage(self, source, derivative, *, files, servers, reserve=0, batches=None):
        """Copy only when grants require it. Verify and publish without replacing user files."""
        report = await self.preflight(source, derivative, files=files, servers=servers,
                                      reserve=reserve, batches=batches)
        report['staged'] = {}
        if not report['stage_for']:
            return report
        dst = self.roots[derivative]
        for name in files:
            src = locate(self.roots[source], name)
            sha = digest(src)
            leaf = 'staged-' + identity([source, name, sha]) + src.suffix
            dest = dst / leaf
            fs.check(dest, output=True)
            if not os.path.lexists(dest):
                with tempfile.TemporaryDirectory(dir=dst) as scratch:
                    temp = Path(scratch) / 'snapshot'
                    shutil.copyfile(src, temp)
                    require(digest(temp) == sha == digest(src), 'changed')
                    fs.publish(temp, dest)
            require(not src.samefile(dest) and digest(dest) == sha == digest(src), 'stale_stage')
            report['staged'][name] = dict(path=leaf, sha256=sha)
        return report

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
        require(set(args) <= set(desc.input_schema.get('properties', {})), 'unexpected_input')
        require(Draft202012Validator(desc.input_schema).is_valid(args), 'schema_mismatch')
        result = await asyncio.wait_for(session.call_tool(tool, args), 60)
        value = result.structured_content
        if result.is_error or isinstance(value, dict) and (
                value.get('error') or value.get('status') == 'error' or value.get('ok') is False):
            raise ToolFailure(server, tool, value if isinstance(value, dict) else {})
        if desc.output_schema:
            require(Draft202012Validator(desc.output_schema).is_valid(value), 'bad_result')
        if value is None:
            require(len(result.content) == 1, 'bad_result')
            text = result.content[0].text
            if server == 'pandoc':
                require(not any(line.startswith('Error:') or '→ Error:' in line
                                for line in text.splitlines()), 'conversion_failed')
                value = dict(status='ok', text=text)
            else:
                value = json.loads(text)
        require(isinstance(value, dict), 'bad_result')
        if value.get('error') or value.get('status') == 'error' or value.get('ok') is False:
            raise ToolFailure(server, tool, value)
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
                                receipt.update(status='failed', error=str(exc) if isinstance(exc, ToolFailure) else type(exc).__name__)
            current[step.id] = self.receipts[step.id] = receipt
            self.save()
        return {k: v['status'] for k, v in current.items()}
