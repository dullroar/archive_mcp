"""Local archive intake over stdio. No retirement or mutations of input archives."""
import functools
import json
import sys
import zipfile
from importlib.metadata import version as package_version
from typing import Any, Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs
import archives
import blogger
import conversion
import packing
import extraction
import intake
import jobs
import inventories
import suite_advertise
from suite_descriptors import DESCRIPTORS

DISCOVERY_FIELDS = {
    'contract_version': {'type': 'integer', 'const': 1, 'default': None},
    'tool': {'type': 'string', 'pattern': '^[a-z][a-z0-9_-]{0,63}$', 'default': None},
    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20},
    'cursor': {'type': 'string', 'minLength': 1, 'maxLength': 4096, 'default': None},
}


class ArchiveServer(MCPServer):
    """Handle discovery before the SDK fills defaults or discards extra fields."""

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            if tool.name == 'capabilities':
                schema = tool.input_schema
                tool.input_schema = dict(schema, properties=DISCOVERY_FIELDS | schema['properties'])
        return tools

    async def call_tool(self, name, arguments, context=None):
        if name in ('cache_extraction_plan', 'run_extraction_job') and (
                'recover_album_spaces' in arguments or 'recover_album_periods' in arguments):
            raise ToolError('selection')
        if name == 'capabilities':
            query = arguments.copy()
            options = fs.pop_options(query)
            try:
                with fs.scope(**options):
                    if query:
                        tools = await self.list_tools()
                        schemas = {t.name: (t.input_schema, t.output_schema) for t in tools}
                        protocol = context.protocol_version if context else suite_advertise.REVIEWED_PROTOCOL
                        result = discovery(schemas, protocol, query)
                        return CallToolResult(structured_content=result,
                                              content=[TextContent(type='text', text=json.dumps(result))])
            except fs.Denied as exc:
                raise ToolError(exc.code) from exc
        return await super().call_tool(name, arguments, context)


mcp = ArchiveServer('archive', version=package_version('mcp'), log_level='WARNING')
VERSION = '0.8.0'
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Name = Annotated[str, Field(min_length=1, max_length=2048)]
Token = Annotated[str, Field(pattern='^[a-f0-9]{64}$')]
Offset = Annotated[int, Field(ge=0, le=archives.MAX_ENTRIES)]
Count = Annotated[int, Field(ge=1, le=intake.PAGE)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: Identifier
    root: Identifier = 'default'
    path: Name


class ExpectedFile(Input):
    expected_size: int = Field(ge=0, le=2**63 - 1)
    expected_sha256: Token


class ArticleAnchor(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: Identifier
    permalink: Name | None
    body_fingerprint: str = Field(pattern='^text-v1:[a-f0-9]{64}$')
    media_fingerprint: str = Field(pattern='^media-v1:[a-f0-9]{64}$')


class PackInput(Input):
    member: Name


Sources = Annotated[list[Input], Field(min_length=1, max_length=extraction.MAX_PARTS)]
Selection = Annotated[list[Token], Field(min_length=1, max_length=10000)]


def records(items):
    return [i.model_dump() for i in items]


def checked(fn):
    @functools.wraps(fn)
    def invoke(*args, **kwargs):
        try:
            result = fn(*args, **kwargs)
            intake.require(len(json.dumps(result)) <= 512 * 1024, 'response_limit')
            return result
        except archives.ZIP_ERRORS:
            return {'error': 'invalid_archive'}
        except (ValueError, OSError) as exc:
            return {'error': intake.error(exc)}
    return invoke


def guarded(fn):
    return mcp.tool(structured_output=True)(fs.scoped(checked(fn)))


@checked
def discovery(schemas, protocol, query):
    return suite_advertise.page('archive', DESCRIPTORS, schemas, protocol, query)


@mcp.tool(structured_output=True)
def list_roots() -> dict[str, Any]:
    """Discover local roots and currently mounted removable storage."""
    return fs.list_roots(*intake.configured())


def page(rows, start, limit):
    intake.require(start <= len(rows), 'offset')
    end = min(len(rows), start + limit)
    while end > start + 1 and len(json.dumps(rows[start:end])) > 460000:
        end = start + (end - start) // 2
    return {'rows': rows[start:end], 'total': len(rows), 'next': end if end < len(rows) else None}


@guarded
def capabilities() -> dict[str, Any]:
    """Discover multi-format archive conversion, ZIP creation, verified extraction and handoffs to media, mail, GPX, Pandoc and metadata."""
    return {'inventory_formats': ['zip', 'zip64', '7z', 'tar.xz'],
            'inventory': 'list_members with inventory_digest on continuation. Check complete and content_verified.',
            'conversion': conversion.formats(), 'handoffs': {
                'large ZIP': 'cache_extraction_plan -> run_extraction_job (apply, progress, verify)',
                'album spaces': 'Select only affected IDs. Set recover_album_spaces on plan_extraction, extract and verify_extraction.',
                'album periods': 'Select only affected IDs. Set recover_album_periods on plan_extraction, extract and verify_extraction.',
                'archives': 'list_archive_formats -> convert_archive -> verified output path or folder',
                'ZIP/KMZ': 'plan_extraction -> extract -> verify_extraction -> gpx.write_gpx for KML',
                'mbox': 'mbox.inspect_mbox -> export_eml -> inspect_eml -> export_attachment',
                'video': 'ffmpeg.probe -> generate_thumbnail -> vips.get_info',
                'image': 'vips.verify_decode -> convert_image -> metadata.compare_metadata',
                'document': 'pandoc.list_pandoc_formats -> pandoc_convert -> metadata.inspect_file',
                'index': 'metadata.query_sqlite -> SELECT extension(path),count(*) FROM files GROUP BY 1',
                'output': 'Use the verified output path under a permitted peer input root. Never pipe bytes.'},
            'version': VERSION, 'backend': 'stdlib zipfile ' + sys.version.split()[0],
            'input_roots': sorted(intake.roots()), 'output_roots': ['derivatives'] if intake.output() else [],
            'paths': 'absolute or root-relative, no globs', 'page': intake.PAGE,
            'inputs': intake.MAX_INPUTS, 'parts': extraction.MAX_PARTS,
            'verify_page': intake.VERIFY_PAGE, 'blogger_bytes': blogger.MAX_HTML,
            'blogger_posts': blogger.MAX_POSTS, 'inventory_depth': intake.MAX_DEPTH, 'max_entries': archives.MAX_ENTRIES,
            'expanded_bytes': archives.MAX_EXPANDED, 'nested_bytes': archives.MAX_NESTED,
            'nesting': archives.MAX_NESTING, 'formats': ['ZIP', 'ZIP64'],
            'create': 'create_zip', 'methods': ['store', 'deflate'], 'volumes': 'independent parts only',
            'read_fields': ['name', 'index', 'timestamp', 'unix_mode', 'size', 'crc32', 'compressed'],
            'unsupported': ['true split volumes', 'encryption', 'in-place edit', 'retire']}


@guarded
def list_archive_formats() -> dict[str, Any]:
    """Discover readable and writable containers and compression layers for convert_archive."""
    return conversion.formats()


@guarded
def convert_archive(item: Input, destination: Name, to: Annotated[str, Field(min_length=1, max_length=48)],
                    token: Token | None = None, start: Offset = 0, limit: Count = 100) -> dict[str, Any]:
    """Convert ZIP, tar, 7z, cpio or compressed streams to a folder or another archive.
    Use to=folder, zip, 7z, tar.gz, tar.bz2, tar.xz, tar.zst or see list_archive_formats.
    Preview without token. Review pages with start=next. Repeat with token and start=0 to publish once.
    Supply a new destination name. Preserve bytes and paths. Discard archive metadata.
    Use plan_extraction for resumable ZIP work. Pass verified output paths to peer tools."""
    intake.require(token is None or start == 0, 'apply_from_start')
    result = conversion.convert(item.model_dump(), destination, to, token)
    rows = result.pop('rows')
    return {**result, **page(rows, start, limit)}


@guarded
def create_zip(items: Annotated[list[PackInput], Field(min_length=1, max_length=1000)],
               destination: Name, method: Literal['store', 'deflate'] = 'deflate',
               token: Token | None = None) -> dict[str, Any]:
    """Preview exact paths and member names. Repeat with the token to publish a verified new ZIP.
    Use a filename in the output root. No overwrite. Pass it to inspect_archive under an input grant."""
    return packing.create(records(items), destination, method, token)


@guarded
def inventory(root: Identifier = 'default', directory: str = '', after: str = '', limit: Count = 100) -> dict[str, Any]:
    """Resume a lexical walk with the returned after cursor on a stable tree."""
    return intake.walk(root, directory, after, limit)


@guarded
def inspect_manifest(items: Annotated[list[Input], Field(max_length=intake.MAX_INPUTS)],
                     start: Offset = 0, hashes: bool = False,
                     previous: dict[Identifier, Token] | None = None) -> dict[str, Any]:
    """Page exact source IDs with per-item status. Pass prior revisions to flag changes."""
    return intake.manifest(records(items), start, previous, hashes)


@guarded
def verify_files(items: Annotated[list[ExpectedFile], Field(max_length=intake.MAX_INPUTS)],
                 start: Offset = 0,
                 limit: Annotated[int, Field(ge=1, le=intake.VERIFY_PAGE)] = intake.VERIFY_PAGE) -> dict[str, Any]:
    """Compare root-relative loose files to expected sizes and SHA-256. Resume with next as start."""
    return intake.verify_files(records(items), start, limit)


@guarded
def index_blogger_page(item: Input, anchors: Annotated[list[ArticleAnchor], Field(max_length=100)] | None = None,
                       start: Offset = 0, limit: Count = 50) -> dict[str, Any]:
    """Index one local UTF-8 Blogger page. Compare optional article anchors against the whole page."""
    result = blogger.index_page(item.model_dump())
    rows = result.pop('rows')
    return {**result, **page(rows, start, limit),
            'comparisons': blogger.reconcile(records(anchors or []), rows)}


@guarded
def inspect_archive(item: Input) -> dict[str, Any]:
    """Inspect ZIP, 7z or TXZ by content without extraction. Check completeness before matching."""
    result = inventories.inventory([item.model_dump()])
    return {**result['archives'][0], 'inventory_digest': result['inventory_digest']}


@guarded
def list_members(items: Sources, mode: Literal['list', 'hash', 'albums', 'routes'] = 'list',
                 start: Annotated[int, Field(ge=0, le=inventories.MAX_ROWS)] = 0, limit: Count = 50,
                 inventory_digest: Token | None = None) -> dict[str, Any]:
    """Page ZIP, 7z and TXZ without extraction. Repeat the same items and mode with start=next and
    inventory_digest to avoid rescanning. List reads names. Hash checks file bytes. Check complete,
    content_verified and reasons. Albums and nested GPX/KML routes are ZIP-only. Never hydrate."""
    intake.require(not fs.selection_options()['allow_hydration'], 'no_hydration')
    if mode in ('list', 'hash'):
        result = inventories.inventory(records(items), mode == 'hash', inventory_digest)
        summary = {key: value for key, value in result.items() if key != 'rows'}
        return {**summary, **page(result['rows'], start, limit)}
    intake.require(inventory_digest is None, 'invalid_mode')
    budget = {'entries': archives.MAX_ENTRIES, 'bytes': archives.MAX_EXPANDED}
    rows, errors = [], []
    intake.require(len({i.id for i in items}) == len(items), 'duplicate_id')
    for item in items:
        try:
            rows.extend(archives.visit(item.model_dump(), mode, deep=mode == 'routes', budget=budget)['rows'])
        except (OSError, ValueError, *archives.ZIP_ERRORS) as exc:
            if mode == 'routes':
                raise
            errors.append({'id': item.id, 'error': intake.error(exc)})
    if mode == 'albums':
        archives.associations(rows)
    return {**page(rows, start, limit), 'errors': errors}


@guarded
def compare_archives(items: Sources, loose: Annotated[list[Input], Field(max_length=200)],
                     start: Offset = 0, limit: Count = 50) -> dict[str, Any]:
    """Report nonempty size/SHA-256 groups and every occurrence. No disk savings inferred."""
    rows = extraction.build(records(items))['rows']
    for item, record in zip(loose, intake.manifest(records(loose), hashes=True)['rows']):
        rows.append({**item.model_dump(), **record})
    return {**page(intake.duplicates(rows), start, limit),
            'errors': [{'id': row['id'], 'status': row['status']} for row in rows if row['status'] != 'ok']}


@guarded
def cache_extraction_plan(items: Sources, routes: bool = False, selected: Selection | None = None,
                          cursor: Name | None = None) -> dict[str, Any]:
    """Build a private 24-hour ZIP plan on disk. Review every page with cursor=next_cursor.
    Keep all items, roots, flags and selection identical. Pages do not rehash the ZIP.
    Supply plan_id and approved token to run_extraction_job. Use plan_extraction for a disk-free preview."""
    return jobs.page(records(items), routes, selected, cursor)


@guarded
def run_extraction_job(items: Sources, plan_id: Token, token: Token, action: Literal['apply', 'progress', 'verify'],
                       routes: bool = False, selected: Selection | None = None,
                       batch_size: Annotated[int, Field(ge=1, le=archives.MAX_ENTRIES)] = archives.MAX_ENTRIES
                       ) -> dict[str, Any]:
    """Run or resume an approved cached ZIP plan independently of review page size.
    Apply can process the entire plan. Progress checks output files. Verify checks the ZIP and ledger."""
    return jobs.run(records(items), plan_id, token, routes, selected, action, batch_size)


@guarded
def plan_extraction(items: Sources, routes: bool = False, selected: Selection | None = None,
                    start: Offset = 0, limit: Count = 50, recover_album_spaces: bool = False,
                    recover_album_periods: bool = False) -> dict[str, Any]:
    """Hash without writing. Review all pages before extract. For Takeout Google Photos
    albums with trailing spaces or periods, select only affected IDs in one ZIP and set
    recover_album_spaces or recover_album_periods. Use one flag per plan. Recovery writes
    only ID-based .bin names and preserves original names in the ledger."""
    plan = extraction.build(records(items), routes, selected, recover_album_spaces=recover_album_spaces,
                            recover_album_periods=recover_album_periods)
    rows = plan.pop('rows')
    return {**plan, **page(rows, start, limit)}


@guarded
def extract(items: Sources, token: Token, routes: bool = False, selected: Selection | None = None,
            limit: Count = 100, recover_album_spaces: bool = False,
            recover_album_periods: bool = False) -> dict[str, Any]:
    """Apply the preview with the same selection, roots and recovery flag. Repeat to resume."""
    return extraction.apply(records(items), token, routes, selected, limit=limit,
                            recover_album_spaces=recover_album_spaces, recover_album_periods=recover_album_periods)


@guarded
def verify_extraction(items: Sources, token: Token, routes: bool = False,
                      selected: Selection | None = None, recover_album_spaces: bool = False,
                      recover_album_periods: bool = False) -> dict[str, Any]:
    """Reopen and verify with the original selection, roots and recovery flag. Never repair or retire."""
    return extraction.apply(records(items), token, routes, selected, verify=True,
                            recover_album_spaces=recover_album_spaces, recover_album_periods=recover_album_periods)


if __name__ == '__main__':
    mcp.run()
