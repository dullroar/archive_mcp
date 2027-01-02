"""Archive suite v1. Use real stdio, synthetic ZIPs and private scratch roots."""
import hashlib
import json
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import intake
import mcp_fs_policy as fs
import server
import suite_advertise
from host import Artifact, Host
from smoke import connect
from suite_descriptors import DESCRIPTORS
from test_zip import package


EXAMPLE = json.loads(r'''{
  "protocol": "2025-11-25",
  "input_schema": {
    "type": "object",
    "properties": {
      "contract_version": {
        "type": "integer",
        "const": 1,
        "default": null
      },
      "tool": {
        "type": "string",
        "pattern": "^[a-z][a-z0-9_-]{0,63}$",
        "default": null
      },
      "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": 100,
        "default": 20
      },
      "cursor": {
        "type": "string",
        "minLength": 1,
        "maxLength": 4096,
        "default": null
      },
      "allow_appdata_write": {
        "default": false,
        "type": "boolean"
      },
      "allow_hydration": {
        "default": false,
        "type": "boolean"
      },
      "include_hidden": {
        "default": false,
        "type": "boolean"
      },
      "input_root": {
        "default": null,
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ]
      },
      "output_root": {
        "default": null,
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ]
      }
    }
  },
  "output_schema": {
    "type": "object",
    "additionalProperties": true
  },
  "request": {
    "contract_version": 1,
    "tool": "capabilities",
    "limit": 20
  },
  "response": {
    "contract_version": 1,
    "server": "archive",
    "status": "ok",
    "operations": [
      {
        "tool": "capabilities",
        "action": "discover",
        "subject": "archive.capabilities",
        "meaning": "support",
        "inputs": [],
        "outputs": [],
        "schema_digest": "8d185b900aba0855c3261706698624457271c251647b65b33d6a3c345633f308",
        "options": [
          {
            "field": "contract_version",
            "type": "integer",
            "required": false
          },
          {
            "field": "tool",
            "type": "string",
            "required": false
          },
          {
            "field": "limit",
            "type": "integer",
            "required": false
          },
          {
            "field": "cursor",
            "type": "string",
            "required": false
          }
        ],
        "units": {},
        "continuation": {
          "field": "cursor",
          "type": "string",
          "next": "next_cursor",
          "terminal": null,
          "query": "same_selection"
        },
        "approval": "none",
        "availability": "unknown",
        "reason": "not_probed",
        "effect": "read",
        "private": false,
        "probe": null,
        "proofs": [
          "native_status"
        ],
        "limits": {
          "request_bytes": 524288,
          "timeout_seconds": 600
        },
        "native_only": null,
        "details": {}
      }
    ],
    "next_cursor": null,
    "warnings": []
  },
  "stale_request": {
    "contract_version": 1,
    "tool": "capabilities",
    "limit": 20,
    "cursor": "invalid"
  },
  "stale_response": {
    "contract_version": 1,
    "server": "archive",
    "status": "error",
    "operations": [],
    "next_cursor": null,
    "warnings": [
      "stale_cursor"
    ]
  },
  "pagination": {
    "request": {
      "contract_version": 1,
      "limit": 1
    },
    "order": [
      "cache_extraction_plan",
      "capabilities",
      "compare_archives",
      "convert_archive",
      "create_zip",
      "extract",
      "index_blogger_page",
      "inspect_archive",
      "inspect_manifest",
      "inventory",
      "list_archive_formats",
      "list_members",
      "list_roots",
      "plan_extraction",
      "run_extraction_job",
      "verify_extraction",
      "verify_files"
    ],
    "terminal": null,
    "expired": {
      "contract_version": 1,
      "server": "archive",
      "status": "error",
      "operations": [],
      "next_cursor": null,
      "warnings": [
        "stale_cursor"
      ]
    }
  }
}''')

# The native format probe and interpreter version depend on the installation.
LEGACY = {
    "inventory_formats": ["zip", "zip64", "7z", "tar.xz"],
    "inventory": "list_members with inventory_digest on continuation. Check complete and content_verified.",
    "handoffs": {
        "large ZIP": "cache_extraction_plan -> run_extraction_job (apply, progress, verify)",
        "album spaces": "Select only affected IDs. Set recover_album_spaces on plan_extraction, extract and verify_extraction.",
        "album periods": "Select only affected IDs. Set recover_album_periods on plan_extraction, extract and verify_extraction.",
        "archives": "list_archive_formats -> convert_archive -> verified output path or folder",
        "ZIP/KMZ": "plan_extraction -> extract -> verify_extraction -> gpx.write_gpx for KML",
        "mbox": "mbox.inspect_mbox -> export_eml -> inspect_eml -> export_attachment",
        "video": "ffmpeg.probe -> generate_thumbnail -> vips.get_info",
        "image": "vips.verify_decode -> convert_image -> metadata.compare_metadata",
        "document": "pandoc.list_pandoc_formats -> pandoc_convert -> metadata.inspect_file",
        "index": "metadata.query_sqlite -> SELECT extension(path),count(*) FROM files GROUP BY 1",
        "output": "Use the verified output path under a permitted peer input root. Never pipe bytes."
    },
    "version": "0.8.0",
    "input_roots": ["fixture"],
    "output_roots": ["derivatives"],
    "paths": "absolute or root-relative, no globs",
    "page": 200,
    "inputs": 10000,
    "parts": 32,
    "verify_page": 300,
    "blogger_bytes": 8388608,
    "blogger_posts": 500,
    "inventory_depth": 64,
    "max_entries": 50000,
    "expanded_bytes": 68719476736,
    "nested_bytes": 268435456,
    "nesting": 3,
    "formats": ["ZIP", "ZIP64"],
    "create": "create_zip",
    "methods": ["store", "deflate"],
    "volumes": "independent parts only",
    "read_fields": ["name", "index", "timestamp", "unix_mode", "size", "crc32", "compressed"],
    "unsupported": ["true split volumes", "encryption", "in-place edit", "retire"]
}


class Discovery(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        self.src, self.dest, self.state = (self.base / name for name in ('in', 'out', 'state'))
        for path in (self.src, self.dest, self.state):
            path.mkdir()
        self.scope = dict(input_root=str(self.src), output_root=str(self.dest))

    @asynccontextmanager
    async def archive(self):
        env = {'ARCHIVE_INPUT_ROOTS': json.dumps({'fixture': str(self.src)}),
               'ARCHIVE_OUTPUT_ROOT': str(self.dest)}
        async with connect('archive', Path(__file__).resolve().parent, env, self.state) as session:
            self.client, self.tools, self.info = session
            yield

    async def call(self, name, **args):
        result = await self.client.call_tool(name, args)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    async def test_native_and_public_discovery(self):
        async with self.archive():
            formats = await self.call('list_archive_formats')
            self.assertEqual(formats['aliases']['tgz'], 'tar.gz')
            native = dict(LEGACY, conversion=formats, backend='stdlib zipfile ' + sys.version.split()[0])
            self.assertEqual(await self.call('capabilities'), native)
            self.assertEqual(await self.call('capabilities', **self.scope), native)
            self.assertEqual(await self.call('capabilities', output_root=str(self.src)), {'error': 'path_denied'})

            desc = self.tools['capabilities']
            self.assertEqual(desc.input_schema, EXAMPLE['input_schema'])
            self.assertEqual(desc.output_schema, EXAMPLE['output_schema'])
            self.assertEqual(self.info.protocol_version, EXAMPLE['protocol'])
            self.assertEqual(await self.call('capabilities', **EXAMPLE['request']), EXAMPLE['response'])
            self.assertEqual(await self.call('capabilities', **EXAMPLE['stale_request']), EXAMPLE['stale_response'])
            order = EXAMPLE['pagination']['order']
            self.assertEqual(sorted(self.tools), order)
            self.assertEqual(sorted(DESCRIPTORS), order)
            # Pin the full reviewed roster independently of the server's local copy.
            self.assertEqual(intake.identity(DESCRIPTORS),
                             'b35397e789bf7c1a0688c07fa85a43ae4483bf9312cb3892d7f32b61f347db19')
            rows = [DESCRIPTORS[name] for name in order]
            for row in rows:
                tool = self.tools[row['tool']]
                pair = [tool.input_schema, tool.output_schema, self.info.protocol_version]
                encoded = json.dumps(pair, sort_keys=True, separators=(',', ':')).encode()
                self.assertEqual(row['schema_digest'], hashlib.sha256(encoded).hexdigest(), row['tool'])
            public = dict(EXAMPLE['response'], operations=rows)
            self.assertEqual(await self.call('capabilities', contract_version=1), public)
            result = await self.client.call_tool('capabilities', dict(contract_version=1, **self.scope))
            self.assertEqual(result.structured_content, public)
            for private in (str(self.base), 'fixture', 'derivatives'):
                self.assertNotIn(private, repr(result))

            query = EXAMPLE['pagination']['request'].copy()
            for index, row in enumerate(rows):
                reply = await self.call('capabilities', **query)
                cursor = reply['next_cursor']
                self.assertEqual(reply, dict(public, operations=[row], next_cursor=cursor))
                if not index:
                    first = cursor
                if index + 1 < len(rows):
                    self.assertIsInstance(cursor, str)
                    query['cursor'] = cursor
            self.assertIsNone(cursor)
            for change in (dict(limit=2), dict(tool='extract')):
                reply = await self.call('capabilities', **(query | change))
                self.assertEqual(reply, EXAMPLE['stale_response'])
            self.assertEqual(await self.call('capabilities'), native)
        async with self.archive():
            reply = await self.call('capabilities', cursor=first, **EXAMPLE['pagination']['request'])
            self.assertEqual(reply, EXAMPLE['stale_response'])

    async def test_raw_arguments(self):
        async with self.archive():
            private = 'private_request_value'
            invalid = [dict(tool='extract'), dict(limit=20), dict(cursor=private), dict(extra=private)]
            invalid += [dict(contract_version=v) for v in (True, 1.0, '1', None, 2)]
            invalid += [dict(contract_version=1, **{key: value}) for key, values in (
                ('extra', [private]), ('limit', [True, 1.0, '1', None, 0, 101]),
                ('tool', [False, None, '', '../' + private]), ('cursor', [1, None, '', 'x' * 4097])
            ) for value in values]
            for args in invalid:
                with self.subTest(keys=list(args)):
                    result = await self.client.call_tool('capabilities', args)
                    self.assertEqual(result.structured_content, dict(EXAMPLE['stale_response'],
                                                                    warnings=['invalid_request']))
                    self.assertNotIn(private, repr(result))
            for bad in (dict(include_hidden=1), dict(input_root=False), dict(allow_hydration='true')):
                result = await self.client.call_tool('capabilities', dict(contract_version=1, **bad))
                self.assertTrue(result.is_error)

    async def test_live_contract_and_expiry(self):
        # Vary the live tools without changing the server version or the reviewed rows.
        tools = await server.mcp.list_tools()
        ctx = SimpleNamespace(protocol_version='2025-06-18')

        async def discover(**query):
            result = await server.mcp.call_tool('capabilities', dict(contract_version=1, **query), ctx)
            return result.structured_content

        with patch('server.conversion.formats', side_effect=AssertionError), \
                patch('server.intake.roots', side_effect=AssertionError), \
                patch('server.intake.output', side_effect=AssertionError), \
                patch.object(suite_advertise, 'page', wraps=suite_advertise.page) as page:
            reply = await discover(**self.scope)
            self.assertEqual(page.call_args.args[-1], {'contract_version': 1})
            by_name = {t.name: t for t in tools}
            for row in reply['operations']:
                tool = by_name[row['tool']]
                self.assertEqual(row['schema_digest'], intake.identity(
                    [tool.input_schema, tool.output_schema, ctx.protocol_version]))
            self.assertEqual(len(reply['operations']), 17)
        with patch.object(suite_advertise, 'time') as clock:
            clock.monotonic.return_value = 10
            cursor = (await discover(limit=1))['next_cursor']
            clock.monotonic.return_value = 309
            self.assertEqual((await discover(limit=1, cursor=cursor))['status'], 'ok')
            clock.monotonic.return_value = 310
            self.assertEqual(await discover(limit=1, cursor=cursor), EXAMPLE['pagination']['expired'])
        for field, value, warning in [('name', 'replacement', 'listing_changed'),
                                      ('output_schema', {'type': 'string'}, 'contract_changed'),
                                      ('input_schema', {'type': 'object'}, 'contract_changed')]:
            changed = [t.model_copy(update={field: value}) if t.name == 'extract' else t for t in tools]
            with patch.object(server.mcp, 'list_tools', return_value=changed):
                self.assertEqual(await discover(), dict(EXAMPLE['stale_response'], warnings=[warning]))
                self.assertEqual((await discover(tool='inventory'))['status'], 'ok')
        with patch.object(suite_advertise, 'page', return_value={'data': 'x' * 524288}):
            self.assertEqual(await discover(), {'error': 'response_limit'})

    def source(self, entries):
        self.original = package(entries)
        self.path = self.src / 'sample.zip'
        self.path.write_bytes(self.original)
        return dict(self.scope, items=[dict(id='sample', root='fixture', path=self.path.name)])

    def check_ledger(self, plan, rows):
        folder = self.dest / plan['folder']
        ledger = (folder / 'ledger.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual([json.loads(line) for line in ledger], rows)
        self.assertEqual(self.path.read_bytes(), self.original)
        return folder

    async def test_cached_routes(self):
        inner = package([(f'{i}.gpx', b'<gpx/>') for i in range(201)] + [('skip.kml', b'x')])
        source = self.source([('inner.zip', inner), ('unrelated', b'x')])
        async with self.archive():
            members, start = [], 0
            while start is not None:
                listing = await self.call('list_members', **source, mode='routes', start=start, limit=200)
                members.extend(listing['rows'])
                self.assertGreater(listing['next'] or listing['total'], start)
                start = listing['next']
            ids = [r['id'] for r in members if r['name'].endswith('.gpx')]
            self.assertEqual(len(ids), 201)
            request = dict(source, routes=True, selected=ids)
            plan = await self.call('cache_extraction_plan', **request)
            self.assertEqual(plan['rejected'], 0)
            rows = plan['rows'].copy()
            cursor = plan['next_cursor']
            self.assertTrue(cursor)
            while cursor is not None:
                page = await self.call('cache_extraction_plan', **request, cursor=cursor)
                self.assertEqual((page['plan_id'], page['token']), (plan['plan_id'], plan['token']))
                self.assertTrue(page['rows'])
                rows.extend(page['rows'])
                self.assertLessEqual(len(rows), plan['total'])
                cursor = page['next_cursor']
            self.assertEqual([r['id'] for r in rows], ids)
            job = dict(request, plan_id=plan['plan_id'], token=plan['token'], action='apply')
            for tool, args in [('cache_extraction_plan', request), ('run_extraction_job', job)]:
                for key in ('recover_album_spaces', 'recover_album_periods'):
                    self.assertNotIn(key, self.tools[tool].input_schema['properties'])
                    for flag in (True, False):
                        result = await self.client.call_tool(tool, args | {key: flag})
                        self.assertTrue(result.is_error)
                        self.assertIn('selection', result.content[0].text)
            for change in (dict(routes=False), dict(selected=ids[:-1]), dict(include_hidden=True),
                           dict(items=[dict(source['items'][0], id='other')]), dict(input_root='.')):
                for tool, args in [('cache_extraction_plan', dict(request, cursor=plan['next_cursor'])),
                                   ('run_extraction_job', job)]:
                    self.assertEqual(await self.call(tool, **(args | change)), {'error': 'stale_plan'})
            for change, error in [(dict(token='0' * 64), 'plan_changed'), (dict(plan_id='0' * 64), 'missing')]:
                self.assertEqual(await self.call('run_extraction_job', **(job | change)), {'error': error})
            self.assertFalse((self.dest / plan['folder']).exists())
            paused = await self.call('run_extraction_job', **job, batch_size=1)
            self.assertEqual((paused['status'], paused['remaining']), ('paused', 200))
            progress = await self.call('run_extraction_job', **dict(job, action='progress'))
            self.assertEqual(progress, dict(status='progress', completed=1, remaining=200, total=201))
            for action in ('apply', 'verify'):
                result = await self.call('run_extraction_job', **dict(job, action=action))
                self.assertEqual(result, dict(status='verified', verified=201, remaining=0, total=201,
                                              folder=plan['folder'], token=plan['token'], plan_id=plan['plan_id']))
            self.check_ledger(plan, rows)

    async def test_album_recovery(self):
        prefix = 'Takeout/Google Photos/Album'
        source = self.source([(prefix + ' /file.jpg', b'one'), (prefix + './file.jpg', b'two')])
        async with self.archive():
            rows = (await self.call('list_members', **source, mode='hash'))['rows']
            flags = ('recover_album_spaces', 'recover_album_periods')
            for index, flag in enumerate(flags):
                member = rows[index]['id']
                request = dict(source, selected=[member], routes=False, **{flag: True})
                preview = await self.call('plan_extraction', **request)
                self.assertEqual(preview['rejected'], 0)
                row, = preview['rows']
                self.assertEqual(row['destination'], f'member-{member}.bin')
                self.assertTrue(row['crc32_verified'])
                self.assertEqual(row['name'], rows[index]['name'])
                both = {key: True for key in flags}
                for change in (both, dict(routes=True), dict(selected=['0' * 64])):
                    self.assertEqual(await self.call('plan_extraction', **(request | change)),
                                     {'error': 'selection'})
                approved = dict(request, token=preview['token'])
                old = await self.call('plan_extraction', **dict(request, **{flag: False}))
                for tool in ('extract', 'verify_extraction'):
                    self.assertTrue((await self.client.call_tool(tool, request)).is_error)
                    for change, error in [(both, 'selection'), (dict(selected=['0' * 64]), 'selection'),
                                          ({flag: False}, 'plan_changed'), (dict(token=old['token']), 'plan_changed')]:
                        self.assertEqual(await self.call(tool, **(approved | change)), {'error': error})
                self.assertFalse((self.dest / preview['folder']).exists())
                for tool in ('extract', 'verify_extraction'):
                    self.assertEqual((await self.call(tool, **approved))['verified'], 1)
                folder = self.check_ledger(preview, [row])
                copy = folder / row['destination']
                self.assertEqual(copy.read_bytes(), (b'one', b'two')[index])
                copy.write_bytes(b'edited')
                for tool in ('extract', 'verify_extraction'):
                    self.assertEqual(await self.call(tool, **approved), {'error': 'modified_copy'})
                    self.assertEqual(copy.read_bytes(), b'edited')
                self.check_ledger(preview, [row])

    async def test_selected_route_handoff(self):
        track = b'<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1"/>'
        inner = package([('track.gpx', track), ('other.kml', b'<kml/>')])
        source = self.source([('nested.zip', inner), ('unrelated', b'x')])
        async with self.archive():
            listing = await self.call('list_members', **source, mode='routes')
            self.assertEqual([r['name'] for r in listing['rows']], ['track.gpx', 'other.kml'])
            request = dict(source, routes=True, selected=[listing['rows'][0]['id']])
            plan = await self.call('plan_extraction', **request)
            row, = plan['rows']
            self.assertEqual(row['sha256'], hashlib.sha256(track).hexdigest())
            approved = dict(request, token=plan['token'])
            other = self.dest / 'other'
            other.mkdir()
            for tool in ('extract', 'verify_extraction'):
                for change, error in [(dict(routes=False), 'selection'), (dict(selected=None), 'plan_changed'),
                                      (dict(output_root=str(other)), 'plan_changed')]:
                    self.assertEqual(await self.call(tool, **(approved | change)), {'error': error})
                result = await self.call(tool, **approved)
                self.assertEqual(result, dict(status='verified', verified=1, remaining=0,
                                              folder=plan['folder'], token=plan['token']))
            folder = self.check_ledger(plan, [row])
            ref = Artifact(root='job', path=plan['folder'] + '/' + row['destination'],
                           media_type='application/gpx+xml', size=row['size'], sha256=row['sha256'],
                           producer='extract', occurrence=row['id'], lifetime='job')
            # The parent owns the live GPX call. Give this synthetic peer only a read grant.
            grants = dict(input_roots=[str(self.dest)], output_roots=[])
            validate = AsyncMock(return_value={'files': [{'status': 'ok'}]})

            async def dispatch(name, args):
                value = grants if name == 'list_roots' else await validate(name, args)
                return SimpleNamespace(is_error=False, structured_content=value)

            peer = SimpleNamespace(call_tool=dispatch)
            tools = {name: SimpleNamespace(input_schema=dict(type='object', properties=properties,
                                                              required=list(properties)), output_schema=None)
                     for name, properties in [('list_roots', {}), ('validate_gpx', {
                         'paths': {'type': 'array', 'items': {'type': 'string'}}, 'input_root': {'type': 'string'}})]}
            clients = {'archive': (self.client, self.tools, self.info), 'gpx': (peer, tools, self.info)}
            host = Host(clients, {'job': self.dest, 'source': self.src}, {}, self.state / 'receipts.json')
            producer = await host.call('archive', 'list_roots')
            self.assertEqual(producer['input_roots'], [str(self.src)])
            self.assertEqual(producer['output_roots'], [str(self.dest)])

            async def handoff(outputs):
                inputs = (await host.call('gpx', 'list_roots'))['input_roots']
                path = ref.verify(host.roots)
                fs.locate(path, roots=outputs, output=True)
                fs.locate(path, roots=inputs, discover=True)
                return await host.call('gpx', 'validate_gpx', paths=[ref.path], input_root=str(self.dest))

            with self.assertRaises(fs.Denied):
                await handoff([str(self.src)])
            with patch.dict(grants, input_roots=[str(self.src)]), self.assertRaises(fs.Denied):
                await handoff(producer['output_roots'])
            validate.assert_not_awaited()
            self.assertEqual(await handoff(producer['output_roots']), {'files': [{'status': 'ok'}]})
            validate.assert_awaited_once_with('validate_gpx', dict(paths=[ref.path], input_root=str(self.dest)))
            (folder / row['destination']).write_bytes(b'x' * len(track))
            with self.assertRaisesRegex(intake.Rejected, 'changed'):
                await handoff(producer['output_roots'])
            self.assertEqual(validate.await_count, 1)
            self.check_ledger(plan, [row])

    async def test_extraction_scope(self):
        source = self.source([('track.gpx', b'<gpx/>')])
        async with self.archive():
            for tool in ('plan_extraction', 'cache_extraction_plan'):
                for path, error in [('../sample.zip', 'unsafe_path'), ('.hidden.zip', 'hidden'),
                                    ('//host/share/file.zip', 'path_denied')]:
                    items = [dict(source['items'][0], path=path)]
                    self.assertEqual(await self.call(tool, items=items), {'error': error})
                for root in (self.src, self.state):
                    self.assertEqual(await self.call(tool, **dict(source, output_root=str(root))),
                                     {'error': 'path_denied'})
                self.assertEqual(await self.call(tool, **dict(source, input_root=str(self.state))),
                                 {'error': 'path_denied'})
            self.assertEqual(await self.call('list_members', **source, mode='routes', allow_hydration=True),
                             {'error': 'no_hydration'})
            self.assertEqual(list(self.dest.iterdir()), [])
            self.assertEqual(list(self.state.iterdir()), [])
        with self.assertRaisesRegex(fs.Denied, 'appdata_write_denied'):
            fs._protect(self.dest / 'AppData' / 'item', dict(fs.selection_options(), drives={'X': 'local'}), True)
