"""MCP-19 local coordinator. Trusted host bindings supply all arguments and roots."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.types import PaginatedRequestParams
from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs
from transport import environment, process_streams, StartupError
from intake import Rejected, component, digest, identity, locate, plain, require
from suite_advertise import valid_request

from tool_policy import ALLOWED, READS, REGISTRY

_retry_scope = ContextVar('retry_scope', default=False)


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
                  unclassified=sorted(tools.keys() - approved),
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
        self.reason = None
        if server == 'metadata' and tool in ('read_metadata', 'verify_metadata_record'):
            reason = value.get('reason')
            if reason in ('field_source_limit', 'record_source_limit', 'header_limit', 'box_limit',
                          'deadline', 'truncated_box', 'truncated_handler', 'fragmented_movie',
                          'movie_layout', 'movie_format', 'invalid_box_size', 'hydration_disabled', 'source_changed'):
                self.reason = reason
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


def _check_pandoc(tool, native):
    text = native['result'] if isinstance(native, dict) else native
    require(isinstance(text, str), 'bad_result')
    if not any(line.startswith('Error:') or '→ Error:' in line for line in text.splitlines()):
        return
    failure = Rejected('conversion_failed')
    if tool == 'pandoc_convert':
        # Count ASCII JSON bytes. Keep the native value only on this rejection.
        try:
            encoded = json.dumps(native, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        except (TypeError, ValueError, OverflowError, RecursionError):
            pass
        else:
            if len(encoded) <= 16 * 1024**2:
                failure.private_result = native
    raise failure


# Validate the private v1 records before trusting a native result.
WEBP_SCHEMA = json.loads(r'''{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "Private WebP preservation evidence v1",
  "description": "Validate the shape before the decision. Negative observations are valid evidence. Never publish this object. Reject duplicate JSON keys before validation.",
  "type": "object",
  "additionalProperties": false,
  "required": ["contract_version","preview","transfer","source_record","pixels","embedded"],
  "properties": {
    "contract_version": {"type":"integer","const":1},
    "preview": {"$ref":"#/$defs/preview"},
    "transfer": {
      "type": "object",
      "additionalProperties": false,
      "required": ["status","preview_sha256","encoder","writer","final","redacted"],
      "properties": {
        "status": {"$ref":"#/$defs/status"},
        "preview_sha256": {"$ref":"#/$defs/hash"},
        "encoder": {"$ref":"#/$defs/tool"},
        "writer": {"$ref":"#/$defs/tool"},
        "final": {"$ref":"#/$defs/file"},
        "redacted": {"type":"boolean"}
      }
    },
    "source_record": {
      "description": "The sidecar check covers the source only.",
      "type": "object",
      "additionalProperties": false,
      "required": ["status","source_sha256","record_sha256"],
      "properties": {"status":{"$ref":"#/$defs/status"},"source_sha256":{"$ref":"#/$defs/hash"},"record_sha256":{"$ref":"#/$defs/hash"}}
    },
    "pixels": {
      "$ref": "#/$defs/readback",
      "unevaluatedProperties": false,
      "required": ["source","final","lossless","coverage"],
      "properties": {
        "source": {"$ref":"#/$defs/decode"},
        "final": {"$ref":"#/$defs/decode"},
        "lossless": {"type":"boolean"},
        "coverage": {"enum":["full_rgba8_including_transparent_rgb","partial","unknown"]}
      }
    },
    "embedded": {
      "$ref": "#/$defs/readback",
      "unevaluatedProperties": false,
      "required": ["origin","inventory"],
      "properties": {"origin":{"enum":["final_webp","sidecar","staged","unknown"]},"inventory":{"$ref":"#/$defs/inventory"}}
    }
  },
  "$defs": {
    "hash": {"type":"string","pattern":"^[a-f0-9]{64}$","maxLength":64},
    "positive": {"type":"integer","minimum":1},
    "status": {"enum":["verified","absent","unavailable","unreadable","changed","unsupported","partial","failed","unknown"]},
    "file": {"type":"object","additionalProperties":false,"required":["size","sha256"],"properties":{"size":{"$ref":"#/$defs/positive"},"sha256":{"$ref":"#/$defs/hash"}}},
    "tool": {
      "description": "Use the canonical implementation ID and exact version of the backend.",
      "type": "object",
      "additionalProperties": false,
      "required": ["id","version"],
      "properties": {"id":{"type":"string","pattern":"^[a-z][a-z0-9_.-]{0,63}$"},"version":{"type":"string","pattern":"^[0-9a-zA-Z][0-9a-zA-Z.+_-]{0,127}$"}}
    },
    "preview": {
      "description": "Pin the SHA-256 of the complete approved private preview. Use sorted keys, ASCII JSON, no spaces and integer numbers. token_sha256 binds the native preview.",
      "type": "object",
      "additionalProperties": false,
      "required": ["policy","source","record_sha256","staged","inventory","tools","private","token_sha256"],
      "properties": {
        "policy": {"const":"webp-preserve-v1"},
        "source": {"$ref":"#/$defs/file"},
        "record_sha256": {"$ref":"#/$defs/hash"},
        "staged": {"$ref":"#/$defs/file"},
        "inventory": {"$ref":"#/$defs/inventory"},
        "tools": {
          "type": "object",
          "additionalProperties": false,
          "required": ["encoder","writer","pixel_reader","metadata_reader"],
          "properties": {"encoder":{"$ref":"#/$defs/tool"},"writer":{"$ref":"#/$defs/tool"},"pixel_reader":{"$ref":"#/$defs/tool"},"metadata_reader":{"$ref":"#/$defs/tool"}}
        },
        "private": {"type":"boolean"},
        "token_sha256": {"$ref":"#/$defs/hash"}
      }
    },
    "readback": {
      "description": "Reopen the final bytes. Bind the observation to the approved inventory, policy and versions.",
      "type": "object",
      "required": ["status","preview_sha256","source_sha256","final_sha256","reader"],
      "properties": {
        "status": {"$ref":"#/$defs/status"},
        "preview_sha256": {"$ref":"#/$defs/hash"},
        "source_sha256": {"$ref":"#/$defs/hash"},
        "final_sha256": {"$ref":"#/$defs/hash"},
        "reader": {"$ref":"#/$defs/tool"}
      }
    },
    "decode": {
      "description": "Hash all straight RGBA8 samples in row order before any transform. Report the effective orientation.",
      "type": "object",
      "additionalProperties": false,
      "required": ["layout","structure_valid","width","height","frames","orientation","color","samples","rgba_sha256"],
      "properties": {
        "layout": {"enum":["jpeg","png","webp","unsupported"]},
        "structure_valid": {"type":"boolean"},
        "width": {"$ref":"#/$defs/positive"},
        "height": {"$ref":"#/$defs/positive"},
        "frames": {"$ref":"#/$defs/positive"},
        "orientation": {"type":"integer","minimum":1,"maximum":8},
        "color": {"enum":["unprofiled_srgb","profiled","unknown","changed"]},
        "samples": {"$ref":"#/$defs/positive"},
        "rgba_sha256": {"$ref":"#/$defs/hash"}
      }
    },
    "inventory": {
      "description": "Each key identifies one category. Report every occurrence. Classify unlisted data as unknown. Report each omission in exclusions.",
      "type": "object",
      "additionalProperties": false,
      "required": ["fields","blocks","conflicts","exclusions"],
      "properties": {
        "fields": {
          "type": "object",
          "additionalProperties": {"$ref":"#/$defs/field"},
          "required": ["title","capture_time","subseconds","offset","orientation","camera_make","camera_model","rights","keywords","gps"],
          "maxProperties": 10
        },
        "blocks": {
          "type": "object",
          "additionalProperties": {"$ref":"#/$defs/block"},
          "required": ["exif","xmp","iptc","icc","thumbnail","unknown","motion","ancillary"],
          "maxProperties": 8
        },
        "conflicts": {"type":"boolean"},
        "exclusions": {"type":"array","maxItems":256,"items":{"type":"string","minLength":1,"maxLength":128}}
      }
    },
    "observation": {"enum":["absent","unavailable","unreadable","changed","unsupported","unknown"]},
    "field": {
      "description": "Hash each typed value in order. Preserve the exact representation, units and precision. Count tag occurrences separately from list elements.",
      "oneOf": [
        {"$ref":"#/$defs/observation"},
        {
          "type": "object",
          "additionalProperties": false,
          "required": ["mode","namespace","representation","precision","unit","count","values_sha256"],
          "properties": {
            "mode": {"const":"typed"},
            "namespace": {"enum":["exif","xmp.dc","xmp.exif","xmp.tiff","xmp.xmp"]},
            "representation": {"enum":["ascii","utf8","uint16","rational"]},
            "precision": {"type":"integer","minimum":0},
            "unit": {"enum":["none","seconds","minutes","degrees"]},
            "count": {"$ref":"#/$defs/positive"},
            "values_sha256": {"type":"array","minItems":1,"maxItems":1024,"items":{"$ref":"#/$defs/hash"}}
          }
        }
      ]
    },
    "block": {
      "description": "Hash the exact metadata payload bytes. Exclude container framing.",
      "oneOf": [
        {"$ref":"#/$defs/observation"},
        {
          "type": "object",
          "additionalProperties": false,
          "required": ["mode","count","sha256"],
          "properties": {"mode":{"const":"bytes"},"count":{"$ref":"#/$defs/positive"},"sha256":{"$ref":"#/$defs/hash"}}
        }
      ]
    }
  }
}''')
_WEBP = {name: Draft202012Validator({'$defs': WEBP_SCHEMA['$defs'], **schema})
         for name, schema in WEBP_SCHEMA['properties'].items()}


async def transfer_webp(paired, destination, inventory, record, stage, approve):
    """Show the full private preview to a trusted approver. Apply once in the same scope."""
    require(_WEBP['source_record'].is_valid(record) and record['status'] == 'verified'
            and inventory.get('status') == stage.get('status') == 'ok'
            and inventory['source']['sha256'] == record['source_sha256'], 'incomplete')
    observed = inventory['inventory']
    require(observed['conflicts'] is False and observed['exclusions'] == [] and
            all(value == 'absent' or isinstance(value, dict)
                for group in ('fields', 'blocks') for value in observed[group].values()), 'incomplete')
    options = dict(destination=destination, record_sha256=record['record_sha256'],
                   encoder=stage['encoder'], pixel_reader=stage['pixel_reader'])
    result = await paired('transfer_webp_metadata', preview=True, **options)
    require(result.get('status') == 'preview' and isinstance(result.get('preview'), dict)
            and isinstance(result.get('preview_token'), str) and result['preview_token'], 'missing_preview')
    preview, token = result['preview'], result['preview_token']
    require(_WEBP['preview'].is_valid(preview), 'bad_preview')
    tools = preview['tools']
    require(preview.get('private') is True and
            preview == dict(policy='webp-preserve-v1', private=True, source=inventory['source'],
                            inventory=inventory['inventory'], staged=stage['staged'], tools=tools,
                            record_sha256=record['record_sha256'],
                            token_sha256=hashlib.sha256(token.encode()).hexdigest()) and
            tools['encoder'] == stage['encoder'] and tools['pixel_reader'] == stage['pixel_reader'] and
            tools['pixel_reader']['id'] != tools['metadata_reader']['id'] and
            {tools['pixel_reader']['id'], tools['metadata_reader']['id']}.isdisjoint(
                {tools['encoder']['id'], tools['writer']['id']}),
            'stale_preview')
    pin = identity(preview)
    require(await approve(preview) == pin == identity(preview), 'approval_required')
    result = await paired('transfer_webp_metadata', preview=False, expected_preview=token,
                          preview_sha256=pin, **options)
    receipt = result.get('transfer')
    require(result.get('status') == 'ok' and _WEBP['transfer'].is_valid(receipt) and
            receipt == dict(status='verified', preview_sha256=pin, encoder=tools['encoder'],
                            writer=tools['writer'], final=result['destination'], redacted=False), 'invalid_transfer')
    return result


def check_webp_readback(preview, approved_sha256, final, pixels, embedded):
    """Match both private receipts to the saved approval. Only the parent decides eligibility."""
    require(_WEBP['preview'].is_valid(preview) and identity(preview) == approved_sha256, 'stale_preview')
    require(_WEBP['pixels'].is_valid(pixels) and _WEBP['embedded'].is_valid(embedded), 'incomplete')
    for receipt, reader in ((pixels, 'pixel_reader'), (embedded, 'metadata_reader')):
        require(receipt.get('status') == 'verified' and receipt.get('reader') == preview['tools'][reader]
                and receipt.get('preview_sha256') == approved_sha256
                and receipt.get('source_sha256') == preview['source']['sha256']
                and receipt.get('final_sha256') == final['sha256'], 'stale_readback')
    require(embedded.get('origin') == 'final_webp' and embedded.get('inventory') == preview['inventory']
            and pixels.get('lossless') is True and pixels.get('coverage') == 'full_rgba8_including_transparent_rgb'
            and pixels['final'] == dict(pixels['source'], layout='webp'), 'incomplete')


class Host:
    """Serial execution. Callers supply reviewed adapters, never a shell or tool output program."""

    def __init__(self, clients, roots, policy, state, *, call_timeouts=None):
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
        self.call_timeouts = dict(call_timeouts or {})
        for key, seconds in self.call_timeouts.items():
            require(key in REGISTRY and type(seconds) is int and 1 <= seconds <= 604800,
                    'invalid_call_timeout')
        # Bind all adapters to discovery, including calls after content routing.
        contracts = {name: {tool: contract(clients, name, tool)
                            for tool in sorted(set(tools) & ALLOWED[name])}
                     for name, (_, tools, _) in clients.items()}
        self._contracts = contracts
        launches = {k: [d['revision'], d['revision_status'], d['entry_sha256'], d['contract_fingerprint']]
                    for k, d in self.diagnostics.items()}
        policies = {f'{s}.{t}': [asdict(p), self.call_timeouts.get((s, t))]
                    for (s, t), p in REGISTRY.items() if s in contracts and t in contracts[s]}
        self.snapshot = identity([sorted((k, str(v)) for k, v in self.roots.items()),
                                  contracts, launches, policies])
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

    async def handoff(self, ref, producer, consumer):
        """Check the exact output receipt and both current grants before a peer reads it."""
        receipt = self.receipts.get(producer.id, {})
        require(ref.producer == producer.id and receipt.get('status') == 'verified' and
                ref.model_dump() in receipt.get('outputs', []), 'missing_receipt')
        require(receipt.get('policy') == self.policy == identity(self.local_policy) and
                receipt.get('fleet') == self.snapshot and
                (receipt.get('version'), receipt.get('contract')) == (producer.version, producer.schema_digest) ==
                contract(self.clients, producer.server, producer.tool), 'stale')
        require(ref.root in self.roots, 'unknown_root')
        root = self.roots[ref.root]
        self._separate(root)
        require(not Path(ref.path).is_absolute() and '..' not in Path(ref.path).parts, 'unsafe_path')
        outputs = await self._grants(producer.server)
        inputs = await self._grants(consumer)
        path = root / ref.path
        fs.locate(path, roots=outputs['output_roots'], output=True)
        fs.locate(path, roots=inputs['input_roots'], discover=True)
        require(plain(ref.verify(self.roots)).st_nlink == 1, 'link')
        return path

    async def _grants(self, server):
        grants = await self.call(server, 'list_roots')
        # A null root list would select the filesystem defaults.
        for key in ('input_roots', 'output_roots'):
            require(isinstance(grants.get(key), list) and
                    all(isinstance(p, str) and Path(p).is_absolute() for p in grants[key]), 'invalid_grants')
        return grants

    def _separate(self, *folders):
        state = self.state.absolute().parent
        fs.check(state, output=True)
        for i, folder in enumerate(folders):
            for other in (state, *folders[:i]):
                require(not folder.is_relative_to(other) and not other.is_relative_to(folder), 'overlap')

    @asynccontextmanager
    async def staged_pair(self, source, derivative, producer, server, scratch, output):
        """Give a trusted binding one private scope for pair reads or preview and apply."""
        require(all(key in self.roots for key in (source.root, derivative.root, scratch, output)),
                'unknown_root')
        work, dst = self.roots[scratch], self.roots[output]
        self._separate(self.roots[source.root], self.roots[derivative.root], work, dst)
        other = await self.handoff(derivative, producer, server)
        original = self.roots[source.root] / source.path
        grants = await self._grants(server)
        # Separate grants cannot be combined to read a pair.
        roots = [Path(p) for p in grants['input_roots']
                 if all(path.is_relative_to(Path(p)) for path in (original, other, work))]
        for path in (original, other, work):
            fs.locate(path, roots=roots, discover=True)
        for path in (work, dst):
            fs.locate(path, roots=grants['output_roots'], output=True)
        source.verify(self.roots)
        require(plain(original).st_nlink == 1 and
                not original.samefile(other) and original.name != other.name, 'alias')
        with tempfile.TemporaryDirectory(dir=work) as name:
            folder = Path(name)
            copies = [(source, original), (derivative, other)]
            for ref, path in copies:
                with path.open('rb') as src, (folder / path.name).open('xb') as dest:
                    shutil.copyfileobj(src, dest)

            def verify():
                fs.check(folder, discover=True)
                for ref, path in copies:
                    fs.check(path, discover=True)
                    ref.verify(self.roots)
                    copy = locate(folder, path.name)
                    require(plain(copy).st_nlink == 1 and copy.stat().st_size == ref.size and
                            digest(copy) == ref.sha256, 'changed')

            async def paired(tool, **options):
                role = {'verify_metadata_record': 'record', 'verify_webp_pixels': 'final',
                        'verify_webp_metadata': 'final', 'transfer_webp_metadata': 'staged'}[tool]
                require(not options.keys() & {'include_hidden', 'allow_hydration', 'allow_appdata_write',
                                              'input_root', 'output_root', 'source', role}, 'unexpected_input')
                if role == 'staged':
                    if options.get('preview', True):
                        require(not options.keys() & {'expected_preview', 'preview_sha256'}, 'unexpected_input')
                    else:
                        require(options.get('expected_preview') and options.get('preview_sha256'),
                                'approval_required')
                        require(await self._grants(server) == grants, 'stale_grants')
                    target = dst / component(options.get('destination'))
                    fs.locate(target, roots=grants['output_roots'], output=True)
                    require(not os.path.lexists(target), 'existing_destination')
                if role == 'final':
                    require(options.get('source_sha256') == source.sha256 and
                            options.get('final_sha256') == derivative.sha256, 'changed')
                verify()
                try:
                    result = await self.call(server, tool, input_root=str(folder), output_root=str(dst),
                                             source=original.name, **{role: other.name}, **options)
                finally:
                    verify()
                if role == 'staged' and options.get('preview', True):
                    preview = result.get('preview', {})
                    require(isinstance(preview, dict) and not os.path.lexists(target) and
                            preview.get('source') == dict(size=source.size, sha256=source.sha256) and
                            preview.get('staged') == dict(size=derivative.size, sha256=derivative.sha256),
                            'stale_preview')
                elif role == 'staged':
                    fs.check(target, discover=True)
                    require(plain(target).st_nlink == 1 and result.get('destination') ==
                            dict(size=target.stat().st_size, sha256=digest(target)), 'changed')
                return result

            yield paired

    @staticmethod
    def replace_state(staged, destination):
        """Publish one local state snapshot, never replay the operation it records."""
        # A concurrent poll can still have the previous file open on Windows.
        # Retry only this rename, for at most 315 ms of total backoff.
        for pause in (0.005, 0.010, 0.020, 0.040, 0.080, 0.160, None):
            try:
                os.replace(staged, destination)
                return
            except PermissionError as exc:
                if pause is None or getattr(exc, 'winerror', None) not in (5, 32):
                    raise
                time.sleep(pause)

    def save(self):
        with tempfile.NamedTemporaryFile(dir=self.state.parent, delete=False, mode='w') as f:
            json.dump(self.receipts, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        self.replace_state(f.name, self.state)

    def plan(self, manifest):
        require(manifest.policy_digest == self.policy == identity(self.local_policy), 'policy_changed')
        seen = set()
        for step in manifest.steps:
            require(step.id not in seen and set(step.depends) <= seen, 'dependency')
            require(not step.retries or (step.server, step.tool) in REGISTRY and
                    REGISTRY[step.server, step.tool].retryable, 'non_idempotent')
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

    async def call(self, server, *selector, **args):
        """A positional selector leaves the native discovery filter in args."""
        if len(selector) > 1 or not selector and 'tool' not in args:
            raise TypeError('expected one tool selector')
        tool = selector[0] if selector else args.pop('tool')
        live = contract(self.clients, server, tool)
        require(server in self.clients, 'missing_server')
        require(live == self._contracts.get(server, {}).get(tool), 'contract_changed')
        policy = REGISTRY[server, tool]
        require(not _retry_scope.get() or policy.retryable and not args.get('allow_hydration'),
                'non_idempotent')
        session, tools, _ = self.clients[server]
        desc = tools[tool]
        require(set(args) <= set(desc.input_schema.get('properties', {})), 'unexpected_input')
        require(Draft202012Validator(desc.input_schema).is_valid(args), 'schema_mismatch')
        if tool == 'capabilities':
            query = {k: v for k, v in args.items() if k in ('contract_version', 'tool', 'limit', 'cursor')}
            require(not query or valid_request(query), 'schema_mismatch')
        timeout = self.call_timeouts.get((server, tool), policy.timeout_seconds)
        result = await asyncio.wait_for(session.call_tool(tool, args), timeout)
        value = result.structured_content
        if result.is_error or isinstance(value, dict) and (
                value.get('error') or value.get('status') == 'error' or value.get('ok') is False):
            raise ToolFailure(server, tool, value if isinstance(value, dict) else {})
        if desc.output_schema:
            require(Draft202012Validator(desc.output_schema).is_valid(value), 'bad_result')
        if value is None:
            require(len(result.content) == 1, 'bad_result')
            text = getattr(result.content[0], 'text', None)
            require(isinstance(text, str), 'bad_result')
            if server == 'pandoc':
                _check_pandoc(tool, text)
                value = dict(status='ok', text=text)
            else:
                value = json.loads(text)
        require(isinstance(value, dict), 'bad_result')
        if server == 'pandoc' and 'result' in value:
            _check_pandoc(tool, value)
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
                            token = _retry_scope.set(_retry_scope.get() or bool(step.retries))
                            try:
                                outputs = await bindings[step.id](self, step, refs)
                            finally:
                                _retry_scope.reset(token)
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
