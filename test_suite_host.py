"""Offline host contracts. The peer sessions use fixed public examples and private files."""
import asyncio
import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, call, patch

from jsonschema import Draft202012Validator

import mcp_fs_policy as fs
from host import (Host, Manifest, Step, ToolFailure, WEBP_SCHEMA, _diagnostics, artifact, contract,
                  check_webp_readback, transfer_webp)
from intake import Rejected, digest, identity, require
from suite_descriptors import DESCRIPTORS
from tool_policy import ALLOWED, REGISTRY


# Group the fixed public keys by effect, privacy, retry and deadline.
POLICIES = {
    name: policy
    for policy, names in {
        ('write', True, False, 86400): '''
            archive.cache_extraction_plan
            archive.extract
            archive.run_extraction_job
            mbox.export_review_index
        ''',
        ('read', False, True, 600): '''
            archive.capabilities
            archive.list_archive_formats
            ffmpeg.capabilities
            file_metadata.capabilities
            file_metadata.version
            gpx.capabilities
            mbox.capabilities
            pandoc.capabilities
            pandoc.list_pandoc_formats
        ''',
        ('read', True, True, 21600): '''
            archive.compare_archives
            archive.index_blogger_page
            archive.inspect_archive
            archive.inspect_manifest
            archive.inventory
            archive.list_members
            archive.plan_extraction
            archive.verify_extraction
            archive.verify_files
        ''',
        ('preview', True, False, 21600): '''
            archive.convert_archive
            archive.create_zip
        ''',
        ('read', True, True, 600): '''
            archive.list_roots
            ffmpeg.list_roots
            file_metadata.list_roots
            gpx.list_roots
            mbox.list_roots
            pandoc.list_roots
            vips.list_roots
        ''',
        ('write', False, False, 7200): '''
            ffmpeg.burn_subtitles
            ffmpeg.compress_video
            ffmpeg.convert_audio
            ffmpeg.convert_video
            ffmpeg.create_contact_sheet
            ffmpeg.create_waveform
            ffmpeg.extract_audio
            ffmpeg.extract_subtitles
            ffmpeg.generate_thumbnail
            ffmpeg.join_clips
            ffmpeg.normalize_audio
            ffmpeg.remux_video
            ffmpeg.resize_video
            ffmpeg.rotate_video
            ffmpeg.split_audio_channels
            ffmpeg.trim_media
            ffmpeg.trim_silence
            vips.adjust_tone
            vips.compose_overlay
            vips.convert_color_profile
            vips.convert_image
            vips.create_contact_sheet
            vips.crop_image
            vips.denoise_image
            vips.extract_page
            vips.flatten_alpha
            vips.flip_image
            vips.make_image_pyramid
            vips.make_mask
            vips.make_tiled_tiff
            vips.pad_image
            vips.preflight_publish
            vips.recover_preview
            vips.resize_image
            vips.rotate_image
            vips.sharpen_image
            vips.split_channels
            vips.strip_icc
            vips.thumbnail
            vips.trim_border
        ''',
        ('read', False, True, 1800): '''
            ffmpeg.list_media_formats
            ffmpeg.probe
            vips.capabilities
            vips.compare_renderings
            vips.get_info
            vips.image_histogram
            vips.list_image_formats
            vips.verify_decode
        ''',
        ('preview', True, False, 7200): '''
            file_metadata.apply_metadata_manifest
            file_metadata.copy_metadata
            file_metadata.export_metadata_csv
            file_metadata.largest_files
            file_metadata.normalize_metadata_dates
            file_metadata.preserve_metadata
            file_metadata.set_author
            file_metadata.set_copyright
            file_metadata.set_description
            file_metadata.set_gps
            file_metadata.strip_metadata
            file_metadata.transfer_webp_metadata
            file_metadata.write_metadata
        ''',
        ('read', True, True, 1800): '''
            file_metadata.audit_metadata
            file_metadata.audit_sensitive_metadata
            file_metadata.compare_metadata
            file_metadata.compare_photo_metadata
            file_metadata.find_inconsistent_metadata
            file_metadata.find_missing_metadata
            file_metadata.inspect_container
            file_metadata.inspect_file
            file_metadata.inventory_document_metadata
            file_metadata.inventory_suffixes
            file_metadata.inventory_webp_source
            file_metadata.query_sqlite
            file_metadata.read_burst_manifest
            file_metadata.read_date_manifest
            file_metadata.read_document_attributes
            file_metadata.read_metadata
            file_metadata.search_landmarks
            file_metadata.verify_metadata_record
            file_metadata.verify_webp_metadata
            gpx.aggregate_gpx
            gpx.compare_gpx
            gpx.inspect_gpx
            gpx.summarize_gpx
            gpx.summarize_timing
            gpx.validate_gpx
            vips.verify_webp_pixels
        ''',
        ('write', True, False, 3600): '''
            gpx.export_elevation_profile
            gpx.export_laps_csv
            gpx.export_points_csv
            gpx.export_segment_csv
            gpx.export_summary_csv
            gpx.export_waypoints_csv
            gpx.write_gpx
            gpx.write_kml
            mbox.export_attachment
            mbox.export_eml
            mbox.export_metadata_csv
        ''',
        ('read', True, True, 3600): '''
            mbox.inspect_eml
            mbox.inspect_mbox
        ''',
        ('write', False, False, 3600): '''
            pandoc.pandoc_convert
        ''',
        ('preview', False, False, 7200): '''
            vips.prepare_image_batch
            vips.review_images
        ''',
    }.items()
    for name in names.split()
}
PROTOCOL = '2025-11-25'
DISCOVERY = json.loads(r'''{
    "archive": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1,"default":null},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null},"allow_appdata_write":{"default":false,"type":"boolean"},"allow_hydration":{"default":false,"type":"boolean"},"include_hidden":{"default":false,"type":"boolean"},"input_root":{"default":null,"anyOf":[{"type":"string"},{"type":"null"}]},"output_root":{"default":null,"anyOf":[{"type":"string"},{"type":"null"}]}}},{"type":"object","additionalProperties":true}],
    "ffmpeg": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}},"additionalProperties":false,"required":["contract_version"]},null],
    "file_metadata": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1,"default":null},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}},"additionalProperties":false},{"type":"object","additionalProperties":true}],
    "gpx": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}},"required":["contract_version"]},{"type":"object","additionalProperties":true}],
    "mbox": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1,"default":null},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}}},{"type":"object","additionalProperties":true}],
    "pandoc": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}},"required":["contract_version"]},{"type":"object","additionalProperties":true}],
    "vips": [{"type":"object","properties":{"contract_version":{"type":"integer","const":1,"default":null},"tool":{"type":"string","pattern":"^[a-z][a-z0-9_-]{0,63}$","default":null},"limit":{"type":"integer","minimum":1,"maximum":100,"default":20},"cursor":{"type":"string","minLength":1,"maxLength":4096,"default":null}},"additionalProperties":false},null]
}''')
GPX_PAIR = json.loads(r'''[{"properties":{"allow_appdata_write":{"default":false,"type":"boolean"},"allow_hydration":{"default":false,"type":"boolean"},"include_hidden":{"default":false,"type":"boolean"},"input_root":{"anyOf":[{"type":"string"},{"type":"null"}],"default":null},"output_path":{"maxLength":1024,"minLength":1,"type":"string"},"output_root":{"anyOf":[{"type":"string"},{"type":"null"}],"default":null},"paths":{"description":"GPX file paths or file-name wildcards under the input roots.","items":{"type":"string"},"maxItems":200,"minItems":1,"type":"array"}},"required":["paths","output_path"],"type":"object"},{"type":"object","additionalProperties":true}]''')
HANDOFFS = json.loads(r'''{
    "ffmpeg": {"producer":{"id":"make","server":"ffmpeg","tool":"generate_thumbnail","request":{"contract_version":1,"options":{"timestamp_seconds":2,"video_index":0},"inputs":{"source":{"path":"clip.mp4"}},"outputs":{"destination":{"path":"frame.jpg"}}}},"arguments":{"timestamp_seconds":2,"video_index":0,"input":"clip.mp4","output":"frame.jpg"},"verified_file":"frame.jpg","consumer":{"id":"check","server":"vips","tool":"get_info","request":{"contract_version":1,"options":{},"inputs":{"source":{"$file":"make","path":"frame.jpg"}}}},"consumer_arguments":{"input_path":"frame.jpg"},"consumer_schema_digest":"f3d1384d8c6febdab3289bdba5132edb541d23d763d9d498f5322e334739bcc3"},
    "gpx": {"producer":{"id":"make","server":"gpx","tool":"write_gpx","request":{"contract_version":1,"options":{},"inputs":{"source":[{"path":"track.gpx"}]},"outputs":{"destination":{"path":"copy.gpx"}}}},"arguments":{"paths":["track.gpx"],"output_path":"copy.gpx"},"verified_file":"copy.gpx","consumer":{"id":"check","server":"file_metadata","tool":"inspect_file","request":{"contract_version":1,"options":{},"inputs":{"source":{"$file":"make","path":"copy.gpx"}}}},"consumer_arguments":{"path":"copy.gpx"},"consumer_schema_digest":"481c48b094e338856d64211f86a7e4696fdd1a5f33744eedc6f435aeb389fb55"},
    "mbox": {"producer":{"id":"make","server":"mbox","tool":"export_review_index","request":{"contract_version":1,"options":{},"inputs":{"source":{"path":"box.mbox"}},"outputs":{"destination":{"path":"review.sqlite"}}}},"arguments":{"path":"box.mbox","output_path":"review.sqlite"},"verified_file":"review.sqlite","consumer":{"id":"check","server":"file_metadata","tool":"query_sqlite","request":{"contract_version":1,"options":{"sql":"SELECT count(*) AS total FROM messages"},"inputs":{"source":{"$file":"make","path":"review.sqlite"}}}},"consumer_arguments":{"sql":"SELECT count(*) AS total FROM messages","path":"review.sqlite"},"consumer_schema_digest":"0458ac717e8a939435c3d14814bf05f8329a17dd35d88d099165e067f94fe6b8"},
    "pandoc": {"producer":{"id":"make","server":"pandoc","tool":"pandoc_convert","request":{"contract_version":1,"options":{"to":"html5","extra_args":["--standalone"]},"inputs":{"source":{"path":"note.md"}},"outputs":{"destination":{"path":"note.html"}}}},"arguments":{"to":"html5","extra_args":["--standalone"],"source_is_file":true,"source":"note.md","output_file":"note.html"},"verified_file":"note.html","consumer":{"id":"check","server":"file_metadata","tool":"read_document_attributes","request":{"contract_version":1,"options":{"fields":["title"]},"inputs":{"source":{"$file":"make","path":"note.html"}}}},"consumer_arguments":{"fields":["title"],"path":"note.html"},"consumer_schema_digest":"62938f00993d33609fbd8cf6483deeb8fd7b5f79c26a63ae65495f1ab580e15d","batch":{"native":"[a.md] → Written to a.html\n[b.md] → Error: denied","status":"partial","items":[{"id":"0","status":"ok","details":{},"warnings":[],"errors":[]},{"id":"1","status":"error","details":{},"warnings":[],"errors":["conversion_failed"]}],"artifacts":[]}}
}''')
MIXED = HANDOFFS['pandoc']['batch']['native']
OBJECT = {'type': 'object', 'additionalProperties': True}
STRING = {'type': 'string'}
ADDITIONS = {
    'ffmpeg': {'capabilities'}, 'gpx': {'capabilities', 'write_kml'},
    'pandoc': {'capabilities'}, 'vips': {'verify_webp_pixels'},
    'metadata': {'inventory_webp_source', 'verify_webp_metadata', 'transfer_webp_metadata'},
}


def internal(name):
    return 'metadata' if name == 'file_metadata' else name


def public(name):
    return 'file_metadata' if name == 'metadata' else name


def desc(inputs=None, outputs=OBJECT):
    return NS(input_schema=deepcopy(inputs or {}), output_schema=deepcopy(outputs))


def fields(*required, **optional):
    props = {key: STRING for key in required} | optional
    return desc(dict(type='object', properties=props, required=list(required), additionalProperties=False))


def response(value):
    return NS(is_error=False, structured_content=value, content=[])


def text_response(text):
    return NS(is_error=False, structured_content=None, content=[NS(text=text)])


def peer(tools, dispatch=None):
    session = NS(call_tool=AsyncMock(side_effect=dispatch, return_value=response({})))
    info = NS(protocol_version=PROTOCOL, server_info=NS(version='1'))
    return session, tools, info


def step(clients, name, server, tool, depends=()):
    version, schema = contract(clients, server, tool)
    return Step(id=name, server=server, tool=tool, version=version, schema_digest=schema,
                inputs=list(depends), depends=list(depends), role='check')


class Workspace(IsolatedAsyncioTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src, self.out, self.state = (self.base / n for n in ('input', 'output', 'state'))
        for folder in (self.src, self.out, self.state):
            folder.mkdir()
        self.roots = {'src': self.src, 'out': self.out}
        self.state_file = self.state / 'receipts.json'


class Policies(Workspace):
    async def test_all_policies_and_actual_deadlines(self):
        actual = {f'{public(s)}.{t}': (p.effect, p.private, p.retryable, p.timeout_seconds)
                  for (s, t), p in REGISTRY.items()}
        self.assertEqual(actual, POLICIES)
        self.assertEqual(len(POLICIES), 134)
        self.assertEqual(set(DESCRIPTORS), ALLOWED['archive'])
        for name, row in DESCRIPTORS.items():
            effect, private, _, seconds = POLICIES['archive.' + name]
            self.assertEqual((row['tool'], row['effect'], row['private'], row['limits']['timeout_seconds']),
                             (name, effect, private, seconds))
        clients = {s: peer({t: desc() for t in names}) for s, names in ALLOWED.items()}
        host = Host(clients, {}, {}, self.state_file)
        with patch('host.asyncio.wait_for', wraps=asyncio.wait_for) as wait:
            for key, (effect, _, retry, seconds) in POLICIES.items():
                server, tool = key.split('.')
                await host.call(internal(server), tool)
                self.assertEqual(wait.call_args.args[1], seconds, key)
                self.assertEqual(retry, effect == 'read')
            self.assertEqual(wait.call_count, len(POLICIES))

    async def test_old_new_and_unclassified(self):
        for server, registered in ALLOWED.items():
            old = registered - ADDITIONS.get(server, set())
            for advertised in (old, registered):
                tools = {t: desc() for t in advertised}
                session, _, info = peer(tools)
                unknown = _diagnostics(server, tools, info, {}, None)
                self.assertEqual(unknown['client_discovery'], 'unknown')
                self.assertNotIn('client_missing', unknown)
                report = _diagnostics(server, tools, info, {}, old)
                self.assertEqual(report['available'], sorted(advertised))
                self.assertEqual(report['host_enabled'], sorted(advertised))
                self.assertEqual(report['server_missing'], sorted(registered - advertised))
                self.assertEqual(report['client_missing'], sorted(advertised - old))
                self.assertEqual(report['client_discovery'], 'current' if advertised == old else 'mismatch')
                host = Host({server: (session, tools, info)}, {}, {}, self.state_file)
                for name in registered - advertised:
                    with self.assertRaisesRegex(Rejected, 'missing_tool'):
                        await host.call(server, name)
                session.call_tool.assert_not_awaited()
                await host.call(server, 'list_roots')
        tools = {t: desc() for t in ALLOWED['gpx']}
        session, _, info = peer(tools)
        before = _diagnostics('gpx', tools, info, {}, set(tools))
        tools['future_write'] = tools.pop('write_kml')
        tools['future_write'].description = 'Safe read'
        swapped = _diagnostics('gpx', tools, info, {}, ALLOWED['gpx'])
        self.assertEqual(len(swapped['available']), len(before['available']))
        self.assertNotEqual(swapped['contract_fingerprint'], before['contract_fingerprint'])
        self.assertEqual(swapped['unclassified'], ['future_write'])
        self.assertEqual(swapped['server_missing'], ['write_kml'])
        self.assertEqual(swapped['client_missing'], ['future_write'])
        self.assertEqual(set(swapped['host_enabled']), ALLOWED['gpx'] - {'write_kml'})
        host = Host({'gpx': (session, tools, info)}, {}, {}, self.state_file)
        for server, tool, error in [('gpx', 'future_write', 'unapproved_tool'),
                                    ('gpx', 'write_kml', 'missing_tool'),
                                    ('vips', 'get_info', 'missing_server'),
                                    ('file_metadata', 'inspect_file', 'unapproved_tool')]:
            with self.assertRaisesRegex(Rejected, error):
                await host.call(server, tool)
        session.call_tool.assert_not_awaited()
        await host.call('gpx', 'validate_gpx')

    async def test_discovery_selectors_and_contract_pins(self):
        clients = {internal(s): peer({'capabilities': desc(*pair)}) for s, pair in DISCOVERY.items()}
        host = Host(clients, {}, {}, self.state_file)
        session = clients['archive'][0]
        await host.call('archive', 'capabilities')
        await host.call('archive', tool='capabilities')
        await host.call(server='archive', tool='capabilities')
        await host.call('archive', 'capabilities', contract_version=1, tool='extract')
        self.assertEqual(session.call_tool.await_args_list, [call('capabilities', {})] * 3 + [
            call('capabilities', {'contract_version': 1, 'tool': 'extract'})])
        for server, (session, tools, info) in clients.items():
            target = 'extract' if server == 'archive' else 'list_roots'
            args = dict(contract_version=1, tool=target)
            session.call_tool.reset_mock()
            await host.call(server, 'capabilities', **args)
            session.call_tool.assert_awaited_once_with('capabilities', args)
            with self.assertRaisesRegex(Rejected, 'schema_mismatch'):
                await host.call(server, 'capabilities', tool=target)
            for change in (dict(tool='bad name'), dict(limit=0), dict(contract_version=True),
                           dict(contract_version=2), dict(other=True)):
                with self.assertRaises(Rejected):
                    await host.call(server, 'capabilities', **(args | change))
            for obj, key, value in [(tools['capabilities'], 'input_schema', {}),
                                    (tools['capabilities'], 'output_schema', {'type': 'string'}),
                                    (info, 'protocol_version', 'wrong')]:
                with patch.object(obj, key, value), self.assertRaisesRegex(Rejected, 'contract_changed'):
                    await host.call(server, 'capabilities', **args)
            self.assertEqual(session.call_tool.await_count, 1)
        session = clients['archive'][0]
        session.call_tool.return_value = response([])
        with self.assertRaisesRegex(Rejected, 'bad_result'):
            await host.call('archive', 'capabilities')


class Pandoc(Workspace):
    def setUp(self):
        super().setUp()
        self.args = dict(source='*.md', output_file='pages', to='html5', source_is_file=True)
        convert = fields('source', 'output_file', 'to', source_is_file={'type': 'boolean'})
        convert.output_schema = None
        self.clients = {'pandoc': peer({'pandoc_convert': convert}), 'metadata': peer({'inspect_file': desc()})}
        self.session = self.clients['pandoc'][0].call_tool
        self.host = Host(self.clients, self.roots, {}, self.state_file)

    async def test_private_rejection(self):
        for native in (MIXED, dict(result=MIXED)):
            self.session.reset_mock()
            self.session.return_value = text_response(native) if isinstance(native, str) else response(native)
            with self.assertRaises(Rejected) as caught:
                await self.host.call('pandoc', 'pandoc_convert', **self.args)
            exc = caught.exception
            self.assertIs(type(exc), Rejected)
            self.assertEqual(exc.args, ('conversion_failed',))
            self.assertEqual(str(exc), 'conversion_failed')
            self.assertEqual(repr(exc), "Rejected('conversion_failed')")
            self.assertEqual(exc.private_result, native)
            self.session.assert_awaited_once_with('pandoc_convert', self.args)
            self.session.return_value = response(dict(result='Written'))
            self.assertEqual(await self.host.call('pandoc', 'pandoc_convert', **self.args), dict(result='Written'))
            self.assertFalse(hasattr(self.host, 'private_result'))
            self.assertEqual(self.host.receipts, {})
            self.assertEqual(self.host.diagnostics, {})

    async def test_private_limit_and_non_conversion_errors(self):
        for result, error, code in [
            (response(dict(result=MIXED, other=object())), Rejected, 'conversion_failed'),
            (text_response(MIXED + 'x' * (16 * 1024**2)), Rejected, 'conversion_failed'),
            (response(dict(result=[])), Rejected, 'bad_result'),
            (response(None), Rejected, 'bad_result'),
            (response(dict(error='denied', result=MIXED)), ToolFailure, 'denied'),
            (TimeoutError('transport'), TimeoutError, 'transport'),
        ]:
            self.session.reset_mock()
            self.session.side_effect = [result]
            with self.assertRaisesRegex(error, code) as caught:
                await self.host.call('pandoc', 'pandoc_convert', **self.args)
            self.assertFalse(hasattr(caught.exception, 'private_result'))
            self.session.assert_awaited_once_with('pandoc_convert', self.args)

    async def test_batch_cannot_bind_an_output(self):
        make = step(self.clients, 'make', 'pandoc', 'pandoc_convert')
        check = step(self.clients, 'check', 'metadata', 'inspect_file', ['make'])
        plan = Manifest(steps=[make, check], artifacts={}, policy_digest=self.host.policy)
        self.session.return_value = response(dict(result=MIXED))

        async def batch(host, job, refs):
            await host.call(job.server, job.tool, **self.args)
            self.fail('failed batch reached output binding')

        consumer = AsyncMock()
        result = await self.host.run(plan, {'make': batch, 'check': consumer})
        self.assertEqual(result, {'make': 'failed', 'check': 'blocked'})
        self.session.assert_awaited_once()
        consumer.assert_not_awaited()
        self.assertEqual(self.host.receipts['make']['outputs'], [])
        self.assertEqual(self.host.receipts['make']['error'], 'Rejected')
        for private in ('a.md', 'b.md', 'a.html', 'denied', 'private_result'):
            self.assertNotIn(private, self.state_file.read_text())


# Native consumer pins are separate from the reduced schemas of the offline sessions.
CONSUMERS = {
    ('vips', 'get_info'): 'f3d1384d8c6febdab3289bdba5132edb541d23d763d9d498f5322e334739bcc3',
    ('file_metadata', 'inspect_file'): '481c48b094e338856d64211f86a7e4696fdd1a5f33744eedc6f435aeb389fb55',
    ('file_metadata', 'query_sqlite'): '0458ac717e8a939435c3d14814bf05f8329a17dd35d88d099165e067f94fe6b8',
    ('file_metadata', 'read_document_attributes'): '62938f00993d33609fbd8cf6483deeb8fd7b5f79c26a63ae65495f1ab580e15d',
}


def scoped(root, path):
    return dict(input_root=str(root), output_root=str(path))


class Routes(Workspace):
    async def test_fixed_handoffs(self):
        for name, route in HANDOFFS.items():
            with self.subTest(route=name):
                await self.replay(name, route)

    async def replay(self, name, route):
        producer, consumer = route['producer'], route['consumer']
        target = consumer['server'], consumer['tool']
        server = internal(consumer['server'])
        src = producer['request']['inputs']['source']
        src_name = (src[0] if isinstance(src, list) else src)['path']
        dest = producer['request']['outputs']['destination']['path']
        self.assertEqual(dest, route['verified_file'])
        original = self.src / src_name
        original.write_bytes(b'original')
        path = self.out / dest
        make_args = dict(producer['request']['options'])
        if name == 'ffmpeg':
            make_args.update(input=src_name, output=dest)
        elif name == 'gpx':
            make_args.update(paths=[src_name], output_path=dest)
        elif name == 'mbox':
            make_args.update(path=src_name, output_path=dest)
        else:
            make_args.update(source=src_name, output_file=dest, source_is_file=True)
        make_desc = desc(*GPX_PAIR) if name == 'gpx' else desc(
            dict(type='object', properties=dict.fromkeys(make_args, {}), required=list(make_args)))
        path_key = 'input_path' if server == 'vips' else 'path'
        check_desc = fields(path_key, **{'query_sqlite': {'sql': STRING},
                                        'read_document_attributes': {'fields': {'type': 'array'}}
                                        }.get(consumer['tool'], {}))
        grants = dict(input_roots=[str(self.src)], output_roots=[str(self.out)])
        reads = dict(input_roots=[str(self.out)], output_roots=[])
        outputs = []
        received = []

        async def produce(tool, args):
            if tool == 'list_roots':
                return response(grants)
            outputs.append((tool, args))
            self.assertFalse(path.exists())
            if name == 'mbox':
                with closing(sqlite3.connect(path)) as db:
                    db.execute('CREATE TABLE messages (id INTEGER)')
            else:
                path.write_bytes(b'derivative')
            return response(dict(status='verified', sha256=digest(path), closed=True))

        async def consume(tool, args):
            if tool == 'list_roots':
                return response(reads)
            if tool == 'capabilities':
                self.assertEqual(args, dict(contract_version=1, tool=target[1]))
                return response(dict(server=target[0], status='ok', operations=[
                    dict(tool=target[1], schema_digest=CONSUMERS[target])]))
            received.append((tool, args))
            if name == 'mbox':
                with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                    self.assertEqual(db.execute(args['sql']).fetchall(), [(0,)])
            return response(dict(status='ok'))

        clients = {name: peer({'list_roots': desc(), producer['tool']: make_desc}, produce),
                   server: peer({'list_roots': desc(), consumer['tool']: check_desc,
                                 'capabilities': desc(*DISCOVERY[target[0]])}, consume)}
        host = Host(clients, self.roots, {}, self.state / (name + '.json'))
        make = step(clients, producer['id'], name, producer['tool'])
        check = step(clients, consumer['id'], server, consumer['tool'], ['make'])
        self.assertEqual(check.schema_digest, identity([check_desc.input_schema, OBJECT, PROTOCOL]))
        plan = Manifest(policy_digest=host.policy, steps=[make, check], artifacts={})
        with self.assertRaisesRegex(Rejected, 'contract_changed'):
            host.plan(plan.model_copy(update={'steps': [make, check.model_copy(update={'schema_digest': '0'*64})]}))

        async def write(h, job, refs):
            fs.locate(original, roots=(await h.call(name, 'list_roots'))['input_roots'], discover=True)
            fs.locate(path, roots=grants['output_roots'], output=True)
            result = await h.call(job.server, job.tool, **make_args)
            require(result['status'] == 'verified', 'partial')
            if name == 'mbox':
                require(result['closed'] is True, 'open_index')
            ref = artifact(h.roots, 'out', dest, 'application/octet-stream', job.id, src_name)
            require(ref.sha256 == result['sha256'], 'changed')
            return [ref]

        async def read(h, job, refs):
            ref, = refs
            self.assertEqual(consumer['request']['inputs']['source'], {'$file': ref.producer, 'path': ref.path})
            page = await h.call(job.server, 'capabilities', contract_version=1, tool=job.tool)
            row, = page['operations']
            require((page['server'], row['tool']) == (public(job.server), job.tool) and
                    row['schema_digest'] == route['consumer_schema_digest'], 'contract_changed')
            self.assertEqual(await h.handoff(ref, make, job.server), path)
            args = {path_key: ref.path, **consumer['request']['options']}
            await h.call(job.server, job.tool, **args)
            return []

        self.assertEqual(await host.run(plan, {'make': write, 'check': read}),
                         {'make': 'verified', 'check': 'verified'})
        self.assertEqual(outputs, [(producer['tool'], route['arguments'])])
        self.assertEqual(received, [(consumer['tool'], route['consumer_arguments'])])
        self.assertEqual(original.read_bytes(), b'original')
        self.assertEqual(host.receipts['make']['outputs'][0]['sha256'], digest(path))
        self.assertEqual(host.receipts['check']['contract'], check.schema_digest)
        ref = artifact(host.roots, 'out', dest, 'application/octet-stream', 'make', src_name)
        with patch.dict(CONSUMERS, {target: '0'*64}), self.assertRaisesRegex(Rejected, 'contract_changed'):
            await read(host, check, [ref])
        self.assertEqual(len(received), 1)
        if name == 'mbox':
            for change, code in [(dict(closed=False), 'open_index'), (dict(status='partial'), 'partial')]:
                result = dict(status='verified', closed=True, sha256=digest(path)) | change
                mock = AsyncMock(side_effect=[response(grants), response(result)])
                with patch.object(clients[name][0], 'call_tool', mock), self.assertRaisesRegex(Rejected, code):
                    await write(host, make, [])

    async def test_extraction_grants_and_receipt(self):
        original, ledger, track = self.src / 'sample.zip', self.out / 'ledger.jsonl', self.out / 'track.gpx'
        original.write_bytes(b'synthetic archive')
        ledger.write_bytes(b'{}\n')
        track.write_bytes(b'<gpx/>')
        grants = {'input_roots': [str(self.out)], 'output_roots': [str(self.out)]}
        validate = AsyncMock(return_value=response(dict(status='ok')))

        async def dispatch(name, args):
            if name == 'list_roots':
                return response(grants)
            return await validate(name, args)

        clients = {'archive': peer({'list_roots': desc(), 'verify_extraction': desc()}, dispatch),
                   'gpx': peer({'list_roots': desc(), 'validate_gpx': fields('input_root', paths={'type': 'array'})},
                               dispatch)}
        host = Host(clients, self.roots, {}, self.state_file)
        make = step(clients, 'extract', 'archive', 'verify_extraction')
        ref = artifact(self.roots, 'out', track.name, 'application/gpx+xml', 'extract', 'id')
        plan = Manifest(policy_digest=host.policy, steps=[make], artifacts={})
        await host.run(plan, {'extract': AsyncMock(return_value=[ref])})

        async def read():
            await host.handoff(ref, make, 'gpx')
            await host.call('gpx', 'validate_gpx', paths=[ref.path], input_root=str(self.out))

        with patch.dict(host.receipts, clear=True), self.assertRaisesRegex(Rejected, 'missing_receipt'):
            await read()
        for change in (dict(status='partial'), dict(outputs=[]), dict(contract='wrong')):
            with patch.dict(host.receipts['extract'], change), self.assertRaises(Rejected):
                await read()
        for key in ('input_roots', 'output_roots'):
            with patch.dict(grants, {key: [str(self.src)]}), self.assertRaises(fs.Denied):
                await read()
            with patch.dict(grants, {key: None}), self.assertRaisesRegex(Rejected, 'invalid_grants'):
                await read()
        with patch.object(host, 'state', self.out / 'bad'), self.assertRaisesRegex(Rejected, 'overlap'):
            await read()
        for unsafe in ('../track.gpx', '.hidden', '//host/share/track.gpx', '*.gpx'):
            changed = ref.model_copy(update={'path': unsafe})
            with patch.dict(host.receipts['extract'], outputs=[changed.model_dump()]):
                with self.assertRaises((fs.Denied, Rejected)):
                    await host.handoff(changed, make, 'gpx')
        alias = self.out / 'alias.gpx'
        alias.hardlink_to(track)
        with self.assertRaisesRegex(Rejected, 'link'):
            await read()
        alias.unlink()
        track.write_bytes(b'<bad/>')
        with self.assertRaisesRegex(Rejected, 'changed'):
            await read()
        validate.assert_not_awaited()
        track.write_bytes(b'<gpx/>')
        await read()
        validate.assert_awaited_once_with('validate_gpx', dict(paths=[track.name], input_root=str(self.out)))
        self.assertEqual(original.read_bytes(), b'synthetic archive')
        self.assertEqual(ledger.read_bytes(), b'{}\n')

    async def test_kml_return_requires_verified_new_bytes(self):
        back = self.base / 'return'
        back.mkdir()
        (self.src / 'track.gpx').write_bytes(b'<gpx/>')
        kml = self.out / 'track.kml'
        returned = back / 'roundtrip.gpx'
        grants = dict(input_roots=[str(self.src), str(self.out)], output_roots=[str(self.out), str(back)])
        sent = []

        async def dispatch(tool, args):
            if tool == 'list_roots':
                return response(grants)
            sent.append((tool, args))
            path = Path(args['output_root']) / args['output_path']
            with path.open('xb') as stream:
                stream.write(b'<kml/>' if tool == 'write_kml' else b'<gpx/>')
            return response(dict(status='verified', sha256=digest(path), warnings=['private_loss']))

        tools = {name: desc(*GPX_PAIR) for name in ('write_kml', 'write_gpx')}
        clients = {'gpx': peer(dict(tools, list_roots=desc()), dispatch)}
        host = Host(clients, dict(self.roots, back=back), {}, self.state_file)
        write = step(clients, 'make', 'gpx', 'write_kml')
        read = step(clients, 'back', 'gpx', 'write_gpx', ['make'])
        self.assertEqual(write.schema_digest, read.schema_digest)
        plan = Manifest(policy_digest=host.policy, artifacts={}, steps=[write, read])

        async def convert(h, job, refs):
            if refs:
                src = await h.handoff(refs[0], write, 'gpx')
                dest, root = returned, 'back'
            else:
                src, dest, root = self.src / 'track.gpx', kml, 'out'
            fs.locate(src, roots=grants['input_roots'], discover=True)
            fs.locate(dest, roots=grants['output_roots'], output=True)
            require(not dest.exists(), 'exists')
            result = await h.call(job.server, job.tool, paths=[src.name], output_path=dest.name,
                                  **scoped(src.parent, dest.parent))
            require(result['status'] == 'verified' and digest(dest) == result['sha256'], 'partial')
            return [artifact(h.roots, root, dest.name, 'application/xml', job.id, 'track')]

        bindings = {'make': convert, 'back': convert}
        kml.write_bytes(b'existing')
        self.assertEqual(await host.run(plan, bindings), {'make': 'failed', 'back': 'blocked'})
        self.assertEqual(kml.read_bytes(), b'existing')
        self.assertEqual(sent, [])
        kml.rename(self.out / 'existing.kml')
        self.assertEqual(await host.run(plan, bindings), {'make': 'verified', 'back': 'verified'})
        self.assertEqual(sent, [
            ('write_kml', dict(paths=['track.gpx'], output_path=kml.name, **scoped(self.src, self.out))),
            ('write_gpx', dict(paths=[kml.name], output_path=returned.name, **scoped(self.out, back)))])
        self.assertNotIn('private_loss', self.state_file.read_text())
        self.assertEqual(returned.read_bytes(), b'<gpx/>')


# The fixed example uses the same inventory before and after transfer.
WEBP = json.loads(r'''{
  "tagged_still": {
    "contract_version": 1,
    "preview": {
      "policy": "webp-preserve-v1",
      "source": {"size":1234,"sha256":"41cf6794ba4200b839c53531555f0f3998df4cbb01a4d5cb0b94e3ca5e23947d"},
      "inventory": {
        "fields": {
          "title": {
            "mode": "typed",
            "namespace": "xmp.dc",
            "representation": "utf8",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["532eaabd9574880dbf76b9b8cc00832c20a6ec113d682299550d7a6e0f345e25"]
          },
          "capture_time": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "ascii",
            "precision": 0,
            "unit": "seconds",
            "count": 1,
            "values_sha256": ["a63d99523d1924835b63124844e5688fb7f1ff21fc4ac36bfbc5ad2f61f4e67f"]
          },
          "subseconds": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "ascii",
            "precision": 3,
            "unit": "seconds",
            "count": 1,
            "values_sha256": ["629f4cf9337b0d0c76f305d860f98894cfa8c279516b425747514ca8710deb97"]
          },
          "offset": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "ascii",
            "precision": 0,
            "unit": "minutes",
            "count": 1,
            "values_sha256": ["68c78424059fb82fc48ebf67ba1049abfaede0c10e1e3d3f5b26ac2f4a3959e3"]
          },
          "orientation": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "uint16",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["6b86b273ff34fce19d6b804eff5a3f5747ada4eaa22f1d49c01e52ddb7875b4b"]
          },
          "camera_make": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "ascii",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["4a85827ad80e8635fb4a2b41a3fce1d0f23ba1eb27db0aa84113a7b0ca415d42"]
          },
          "camera_model": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "ascii",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["d3f4ae42faffcb3cb2bdb3f5c577c837018b574982cac0dfce0b3def007f3eaa"]
          },
          "rights": {
            "mode": "typed",
            "namespace": "xmp.dc",
            "representation": "utf8",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["d029f87e3d80f8fd9b1be67c7426b4cc1ff47b4a9d0a8461c826a59d8c5eb6cd"]
          },
          "keywords": {
            "mode": "typed",
            "namespace": "xmp.dc",
            "representation": "utf8",
            "precision": 0,
            "unit": "none",
            "count": 1,
            "values_sha256": ["b1f51a511f1da0cd348b8f8598db32e61cb963e5fc69e2b41485bf99590ed75a","16477688c0e00699c6cfa4497a3612d7e83c532062b64b250fed8908128ed548"]
          },
          "gps": {
            "mode": "typed",
            "namespace": "exif",
            "representation": "rational",
            "precision": 6,
            "unit": "degrees",
            "count": 1,
            "values_sha256": ["fab7bcb9e16f205130d4fa3cc5705d3bfca72f42f902966e5bd3d5c7ff30fe59"]
          }
        },
        "blocks": {
          "exif": {"mode":"bytes","count":1,"sha256":"9f03b95beece0e65f165422d173142b29a93b4ec267386158f6d8b8a79d235e7"},
          "xmp": {"mode":"bytes","count":1,"sha256":"faf36afdfbef88fbc5567b876c57be7431d3cf27f6a2209177db13d331d82752"},
          "iptc": "absent",
          "icc": "absent",
          "thumbnail": "absent",
          "unknown": "absent",
          "motion": "absent",
          "ancillary": "absent"
        },
        "conflicts": false,
        "exclusions": []
      },
      "record_sha256": "6c8b4535ccc87f19061c4646189e33d78f01c8b63dc4e3cb2f630b1796ee93b6",
      "staged": {"size":456,"sha256":"c7ff6dcd94d7161eff5da0585684a8d16fb00090c0f38336d31950819e2f2003"},
      "tools": {
        "encoder": {"id":"encoder","version":"1.0"},
        "writer": {"id":"writer","version":"1.0"},
        "pixel_reader": {"id":"pixel_reader","version":"1.0"},
        "metadata_reader": {"id":"metadata_reader","version":"1.0"}
      },
      "private": true,
      "token_sha256": "0000000000000000000000000000000000000000000000000000000000000000"
    },
    "transfer": {
      "status": "verified",
      "preview_sha256": "0b1492e2aaa362cf8af8c5bc1945aff9ecc1f81b4db550fe5f815e69aa0d9b10",
      "encoder": {"id":"encoder","version":"1.0"},
      "writer": {"id":"writer","version":"1.0"},
      "final": {"size":987,"sha256":"2443630b4620165c8b173e7265e17526fe2787ae594364dd6d839ad58f2fc007"},
      "redacted": false
    },
    "source_record": {
      "status": "verified",
      "source_sha256": "41cf6794ba4200b839c53531555f0f3998df4cbb01a4d5cb0b94e3ca5e23947d",
      "record_sha256": "6c8b4535ccc87f19061c4646189e33d78f01c8b63dc4e3cb2f630b1796ee93b6"
    },
    "pixels": {
      "status": "verified",
      "source_sha256": "41cf6794ba4200b839c53531555f0f3998df4cbb01a4d5cb0b94e3ca5e23947d",
      "final_sha256": "2443630b4620165c8b173e7265e17526fe2787ae594364dd6d839ad58f2fc007",
      "preview_sha256": "0b1492e2aaa362cf8af8c5bc1945aff9ecc1f81b4db550fe5f815e69aa0d9b10",
      "reader": {"id":"pixel_reader","version":"1.0"},
      "lossless": true,
      "coverage": "full_rgba8_including_transparent_rgb",
      "source": {
        "layout": "jpeg",
        "structure_valid": true,
        "width": 3,
        "height": 2,
        "frames": 1,
        "orientation": 1,
        "color": "unprofiled_srgb",
        "samples": 24,
        "rgba_sha256": "1249f09695914cc8bfcdf7d4fb32347985a4e6616c4d44d88938c1b3902ffdc9"
      },
      "final": {
        "layout": "webp",
        "structure_valid": true,
        "width": 3,
        "height": 2,
        "frames": 1,
        "orientation": 1,
        "color": "unprofiled_srgb",
        "samples": 24,
        "rgba_sha256": "1249f09695914cc8bfcdf7d4fb32347985a4e6616c4d44d88938c1b3902ffdc9"
      }
    },
    "embedded": {
      "status": "verified",
      "source_sha256": "41cf6794ba4200b839c53531555f0f3998df4cbb01a4d5cb0b94e3ca5e23947d",
      "final_sha256": "2443630b4620165c8b173e7265e17526fe2787ae594364dd6d839ad58f2fc007",
      "preview_sha256": "0b1492e2aaa362cf8af8c5bc1945aff9ecc1f81b4db550fe5f815e69aa0d9b10",
      "reader": {"id":"metadata_reader","version":"1.0"},
      "origin": "final_webp"
    }
  },
  "host": {
    "approved_preview_sha256": "0b1492e2aaa362cf8af8c5bc1945aff9ecc1f81b4db550fe5f815e69aa0d9b10",
    "current_source": {"size":1234,"sha256":"41cf6794ba4200b839c53531555f0f3998df4cbb01a4d5cb0b94e3ca5e23947d"},
    "published": {"size":987,"sha256":"2443630b4620165c8b173e7265e17526fe2787ae594364dd6d839ad58f2fc007"}
  },
  "public": {
    "tagged_still": {
      "decision": "eligible_for_review",
      "proofs": [
        {"scope":"source_record","status":"verified","evidence":["source_record"],"limits":[]},
        {"scope":"embedded","status":"verified","evidence":["embedded"],"limits":[]},
        {"scope":"pixels","status":"verified","evidence":["pixels"],"limits":[]},
        {"scope":"color","status":"verified","evidence":["color"],"limits":[]},
        {"scope":"privacy","status":"verified","evidence":["privacy"],"limits":[]},
        {"scope":"provenance","status":"verified","evidence":["provenance"],"limits":[]},
        {"scope":"policy","status":"verified","evidence":["policy"],"limits":[]}
      ]
    },
    "missing_readback": {
      "decision": "hold",
      "proofs": [
        {"scope":"source_record","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"embedded","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"pixels","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"color","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"privacy","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"provenance","status":"unknown","evidence":[],"limits":["invalid_evidence"]},
        {"scope":"policy","status":"unknown","evidence":[],"limits":["invalid_evidence"]}
      ]
    },
    "pixel_only": {
      "decision": "hold",
      "proofs": [
        {"scope":"source_record","status":"unavailable","evidence":[],"limits":["unavailable"]},
        {"scope":"embedded","status":"unavailable","evidence":[],"limits":["unavailable"]},
        {"scope":"pixels","status":"verified","evidence":["pixels"],"limits":[]},
        {"scope":"color","status":"unavailable","evidence":[],"limits":["unavailable"]},
        {"scope":"privacy","status":"verified","evidence":["privacy"],"limits":[]},
        {"scope":"provenance","status":"verified","evidence":["provenance"],"limits":[]},
        {"scope":"policy","status":"verified","evidence":["policy"],"limits":[]}
      ]
    },
    "sidecar_only": {
      "decision": "hold",
      "proofs": [
        {"scope":"source_record","status":"verified","evidence":["source_record"],"limits":[]},
        {"scope":"embedded","status":"failed","evidence":[],"limits":["final_embedded_required"]},
        {"scope":"pixels","status":"verified","evidence":["pixels"],"limits":[]},
        {"scope":"color","status":"failed","evidence":[],"limits":["final_embedded_required"]},
        {"scope":"privacy","status":"verified","evidence":["privacy"],"limits":[]},
        {"scope":"provenance","status":"verified","evidence":["provenance"],"limits":[]},
        {"scope":"policy","status":"verified","evidence":["policy"],"limits":[]}
      ]
    },
    "title_only": {
      "decision": "hold",
      "proofs": [
        {"scope":"source_record","status":"verified","evidence":["source_record"],"limits":[]},
        {"scope":"embedded","status":"failed","evidence":[],"limits":["changed"]},
        {"scope":"pixels","status":"verified","evidence":["pixels"],"limits":[]},
        {"scope":"color","status":"verified","evidence":["color"],"limits":[]},
        {"scope":"privacy","status":"verified","evidence":["privacy"],"limits":[]},
        {"scope":"provenance","status":"verified","evidence":["provenance"],"limits":[]},
        {"scope":"policy","status":"verified","evidence":["policy"],"limits":[]}
      ]
    }
  }
}''')
WEBP['tagged_still']['embedded']['inventory'] = deepcopy(WEBP['tagged_still']['preview']['inventory'])
PROOF = Draft202012Validator(WEBP_SCHEMA)


def file_id(path):
    return dict(size=path.stat().st_size, sha256=digest(path))


class WebP(Workspace):
    def test_private_examples_and_parent_projection(self):
        proof = WEBP['tagged_still']
        PROOF.validate(proof)
        host = WEBP['host']
        self.assertEqual(proof['preview']['source'], host['current_source'])
        self.assertEqual(proof['transfer']['final'], host['published'])
        check_webp_readback(proof['preview'], host['approved_preview_sha256'], host['published'],
                            proof['pixels'], proof['embedded'])
        for name, example in WEBP['public'].items():
            self.assertEqual(set(example), {'decision', 'proofs'})
            self.assertEqual(example['decision'], 'eligible_for_review' if name == 'tagged_still' else 'hold')
            self.assertEqual([r['scope'] for r in example['proofs']],
                             ['source_record', 'embedded', 'pixels', 'color', 'privacy', 'provenance', 'policy'])
            for row in example['proofs']:
                self.assertEqual(set(row), {'scope', 'status', 'evidence', 'limits'})
                self.assertIn(row['status'], {'verified', 'failed', 'unknown', 'unavailable'})
                self.assertEqual(row['evidence'], [row['scope']] if row['status'] == 'verified' else [])
                self.assertLessEqual(set(row['limits']),
                                     {'invalid_evidence', 'unavailable', 'final_embedded_required', 'changed'})
        for key, value in [('reader', dict(id='pixel_reader', version='2')), ('final_sha256', '0'*64),
                           ('source_sha256', '0'*64), ('preview_sha256', '0'*64), ('status', 'partial')]:
            with self.assertRaisesRegex(Rejected, 'stale_readback'):
                check_webp_readback(proof['preview'], host['approved_preview_sha256'], host['published'],
                                    dict(proof['pixels'], **{key: value}), proof['embedded'])

    def setUp(self):
        super().setUp()
        self.files = self.base / 'files'
        self.files.mkdir()
        self.roots = {k: self.files / k for k in ('src', 'record', 'stage', 'final', 'work', 'readback')}
        for folder in self.roots.values():
            folder.mkdir()
        self.src = self.roots['src']
        self.original = self.src / 'photo.jpg'
        self.original.write_bytes(b'source')
        self.source = artifact(self.roots, 'src', self.original.name, 'image/jpeg', 'input', 'still')
        self.record = self.roots['record'] / 'photo.metadata.json'
        self.stage = self.roots['stage'] / 'stage.webp'
        self.final = self.roots['final'] / 'final.webp'
        self.grants = dict(input_roots=[str(self.files)],
                           output_roots=[str(p) for k, p in self.roots.items() if k != 'src'])
        self.example = deepcopy(WEBP['tagged_still'])
        self.tools = self.example['preview']['tools']
        self.sent = []
        self.approval = {}
        self.changed_copy = False
        boolean = {'type': 'boolean'}
        roots = ('input_root', 'output_root')
        pair = (*roots, 'source', 'final', 'source_sha256', 'final_sha256')
        metadata = {
            'list_roots': desc(),
            'inventory_webp_source': fields(*roots, 'source'),
            'preserve_metadata': fields(*roots, 'source', 'destination', preview=boolean, expected_preview=STRING),
            'verify_metadata_record': fields(*roots, 'source', 'record'),
            'transfer_webp_metadata': fields(*roots, 'source', 'staged', 'destination', 'record_sha256',
                                             encoder=OBJECT, pixel_reader=OBJECT, preview=boolean,
                                             expected_preview=STRING, preview_sha256=STRING),
            'verify_webp_metadata': fields(*pair, 'preview_sha256'),
        }
        vips = {'list_roots': desc(),
                'convert_image': fields(*roots, 'input_path', 'output_file', 'output_format', 'webp_mode', 'profile'),
                'verify_webp_pixels': fields(*pair, preview_sha256=STRING)}
        self.clients = {'metadata': peer(metadata, self.dispatch), 'vips': peer(vips, self.dispatch)}
        self.host = Host(self.clients, self.roots, {}, self.state_file)

    async def dispatch(self, tool, args):
        if tool == 'list_roots':
            return response(self.grants)
        self.sent.append((tool, args))
        root = Path(args['input_root'])
        output = Path(args['output_root'])
        src = root / args.get('source', args.get('input_path'))
        self.assertEqual(file_id(src), file_id(self.original))
        if tool == 'inventory_webp_source':
            self.assertEqual(args, dict(source=self.original.name, **scoped(self.src, self.roots['record'])))
            return response(dict(status='ok', source=file_id(src), inventory=self.example['preview']['inventory']))
        if tool == 'preserve_metadata':
            self.assertEqual(output / args['destination'], self.record)
            if args['preview']:
                return response(dict(status='preview', preview_token=identity(args)))
            self.assertEqual(args['expected_preview'], identity(self.sent[-2][1]))
            with self.record.open('xb') as stream:
                stream.write(b'record')
            return response(dict(status='ok', destination=file_id(self.record)))
        if tool == 'convert_image':
            self.assertEqual(args, dict(input_path=src.name, output_file=self.stage.name, output_format='webp',
                                        webp_mode='lossless_checked', profile='preserve',
                                        **scoped(self.src, self.roots['stage'])))
            with self.stage.open('xb') as stream:
                stream.write(b'staged')
            return response(dict(status='verified', staged=file_id(self.stage), encoder=self.tools['encoder'],
                                 pixel_reader=self.tools['pixel_reader'], metadata_free=True, full_pixels=True))
        self.assertEqual(root.parent, self.roots['work'])
        self.assertFalse(src.samefile(self.original))
        self.assertEqual(len(list(root.iterdir())), 2)
        if tool == 'verify_metadata_record':
            copy = root / args['record']
            self.assertEqual(file_id(copy), file_id(self.record))
            return response(dict(status='verified', source_sha256=digest(src), record_sha256=digest(copy)))
        if tool == 'transfer_webp_metadata':
            staged = root / args['staged']
            self.assertEqual(file_id(staged), file_id(self.stage))
            self.assertEqual(output / args['destination'], self.final)
            self.assertEqual(args['record_sha256'], digest(self.record))
            self.assertEqual(args['encoder'], self.tools['encoder'])
            self.assertEqual(args['pixel_reader'], self.tools['pixel_reader'])
            if args['preview']:
                self.assertNotIn('expected_preview', args)
                self.assertNotIn('preview_sha256', args)
                self.preview_args = args
                preview = dict(self.example['preview'], source=file_id(src), staged=file_id(staged),
                               record_sha256=digest(self.record))
                self.preview_token = identity([args, preview])
                preview['token_sha256'] = hashlib.sha256(self.preview_token.encode()).hexdigest()
                self.assertFalse(self.final.exists())
                if self.changed_copy:
                    staged.write_bytes(b'edited')
                return response(dict(status='preview', preview=preview, preview_token=self.preview_token))
            self.assertEqual(args, dict(self.preview_args, preview=False, expected_preview=self.preview_token,
                                        preview_sha256=self.approval['pin']))
            with self.final.open('xb') as stream:
                stream.write(b'final')
            transfer = dict(self.example['transfer'], preview_sha256=args['preview_sha256'],
                            final=file_id(self.final))
            return response(dict(status='ok', destination=file_id(self.final), transfer=transfer))
        other = root / args['final']
        self.assertEqual((args['source_sha256'], args['final_sha256']), (digest(src), digest(other)))
        if 'preview_sha256' not in args:
            self.assertEqual(tool, 'verify_webp_pixels')
            self.assertEqual(file_id(other), file_id(self.stage))
            return response(dict(status='ok', staged=file_id(other), encoder=self.tools['encoder'],
                                 pixel_reader=self.tools['pixel_reader']))
        self.assertEqual(file_id(other), file_id(self.final))
        self.assertEqual(args['preview_sha256'], self.approval['pin'])
        key = 'pixels' if tool == 'verify_webp_pixels' else 'embedded'
        receipt = dict(self.example[key], source_sha256=digest(src), final_sha256=digest(other),
                       preview_sha256=args['preview_sha256'])
        return response({'status': 'ok', key: receipt})


    async def produce(self, job, path, operation):
        plan = Manifest(steps=[job], artifacts={}, policy_digest=self.host.policy)
        published = []

        async def write(h, step, refs):
            grants = await h.call(step.server, 'list_roots')
            fs.locate(self.original, roots=grants['input_roots'], discover=True)
            fs.locate(path, roots=grants['output_roots'], output=True)
            require(not path.exists(), 'exists')
            result = await operation()
            require(result == file_id(path), 'changed')
            published.append(artifact(h.roots, step.id, path.name, 'application/octet-stream', step.id, 'still'))
            return published

        self.assertEqual(await self.host.run(plan, {job.id: write}), {job.id: 'verified'})
        return published[0]

    async def prepare(self):
        args = dict(source=self.original.name, **scoped(self.src, self.record.parent))
        self.inventory = await self.host.call('metadata', 'inventory_webp_source', **args)
        self.assertEqual(self.inventory['source'], file_id(self.original))
        save = step(self.clients, 'record', 'metadata', 'preserve_metadata')

        async def preserve():
            options = dict(args, destination=self.record.name)
            result = await self.host.call('metadata', save.tool, preview=True, **options)
            self.assertEqual(result['status'], 'preview')
            self.assertFalse(self.record.exists())
            approved = identity(dict(options, preview=True))
            self.assertEqual(result['preview_token'], approved)
            applied = await self.host.call('metadata', save.tool, preview=False, expected_preview=approved, **options)
            self.assertEqual(applied['status'], 'ok')
            return applied['destination']

        record = await self.produce(save, self.record, preserve)
        async with self.host.staged_pair(self.source, record, save, 'metadata', 'work', 'readback') as pair:
            self.verified = await pair('verify_metadata_record')
        self.assertEqual(self.verified, dict(status='verified', source_sha256=self.source.sha256,
                                             record_sha256=record.sha256))
        self.convert = step(self.clients, 'stage', 'vips', 'convert_image')

        async def convert():
            self.conversion = await self.host.call('vips', self.convert.tool, input_path=self.original.name,
                                                   output_file=self.stage.name, output_format='webp',
                                                   webp_mode='lossless_checked', profile='preserve',
                                                   **scoped(self.src, self.stage.parent))
            self.assertEqual(self.conversion['status'], 'verified')
            self.assertTrue(self.conversion['metadata_free'] and self.conversion['full_pixels'])
            return self.conversion['staged']

        self.staged = await self.produce(self.convert, self.stage, convert)
        async with self.host.staged_pair(self.source, self.staged, self.convert, 'vips', 'work', 'readback') as pair:
            self.checked = await pair('verify_webp_pixels', source_sha256=self.source.sha256,
                                      final_sha256=self.staged.sha256)
        self.assertEqual(self.checked, dict(status='ok', staged=file_id(self.stage),
                                            encoder=self.conversion['encoder'],
                                            pixel_reader=self.conversion['pixel_reader']))

    async def transfer(self, approve):
        async with self.host.staged_pair(self.source, self.staged, self.convert, 'metadata', 'work', 'final') as pair:
            return await transfer_webp(pair, self.final.name, self.inventory, self.verified, self.checked, approve)

    async def test_approved_transfer_and_independent_readback(self):
        await self.prepare()

        async def approve(preview):
            self.assertFalse(self.final.exists())
            self.assertEqual(preview['inventory'], self.inventory['inventory'])
            self.approval = dict(pin=identity(preview), preview=deepcopy(preview))
            return self.approval['pin']

        async def apply():
            self.applied = await self.transfer(approve)
            return self.applied['destination']

        transfer = step(self.clients, 'final', 'metadata', 'transfer_webp_metadata')
        final = await self.produce(transfer, self.final, apply)
        proof = dict(contract_version=1, preview=self.approval['preview'], source_record=self.verified,
                     transfer=self.applied['transfer'])
        for server, tool, key in [('vips', 'verify_webp_pixels', 'pixels'),
                                  ('metadata', 'verify_webp_metadata', 'embedded')]:
            async with self.host.staged_pair(self.source, final, transfer, server, 'work', 'readback') as pair:
                result = await pair(tool, source_sha256=self.source.sha256, final_sha256=final.sha256,
                                    preview_sha256=self.approval['pin'])
                self.assertEqual(result['status'], 'ok')
                proof[key] = result[key]
        self.assertEqual(file_id(self.original), proof['preview']['source'])
        self.assertEqual(file_id(self.final), proof['transfer']['final'])
        PROOF.validate(proof)
        check_webp_readback(proof['preview'], self.approval['pin'], file_id(self.final),
                            proof['pixels'], proof['embedded'])
        self.assertEqual([t for t, _ in self.sent], [
            'inventory_webp_source', 'preserve_metadata', 'preserve_metadata', 'verify_metadata_record',
            'convert_image', 'verify_webp_pixels', 'transfer_webp_metadata', 'transfer_webp_metadata',
            'verify_webp_pixels', 'verify_webp_metadata'])
        self.assertEqual(len({self.sent[i][1]['input_root'] for i in (3, 5, 6, 8, 9)}), 5)
        self.assertEqual(list(self.roots['work'].iterdir()), [])
        self.assertNotIn(self.preview_token, self.state_file.read_text())
        self.host.verify()

    async def test_hold_before_dispatch(self):
        await self.prepare()
        count = len(self.sent)
        approve = AsyncMock()
        separate = [str(p) for p in self.roots.values()]
        with patch.dict(self.grants, input_roots=separate), self.assertRaises(fs.Denied):
            await self.transfer(approve)
        with patch.dict(self.grants, output_roots=[str(self.stage.parent)]), self.assertRaises(fs.Denied):
            await self.transfer(approve)
        with patch.dict(self.host.receipts, clear=True), self.assertRaisesRegex(Rejected, 'missing_receipt'):
            await self.transfer(approve)
        async with self.host.staged_pair(self.source, self.staged, self.convert, 'vips', 'work', 'readback') as pair:
            for key in ('allow_hydration', 'include_hidden', 'allow_appdata_write', 'input_root', 'output_root'):
                with self.assertRaisesRegex(Rejected, 'unexpected_input'):
                    await pair('verify_webp_pixels', **{key: True})
            with self.assertRaisesRegex(Rejected, 'changed'):
                await pair('verify_webp_pixels', source_sha256=self.source.sha256, final_sha256='0'*64)
        self.final.write_bytes(b'existing')
        with self.assertRaisesRegex(Rejected, 'existing_destination'):
            await self.transfer(approve)
        self.assertEqual(self.final.read_bytes(), b'existing')
        self.stage.write_bytes(b'edited')
        with self.assertRaisesRegex(Rejected, 'changed'):
            await self.transfer(approve)
        self.assertEqual(len(self.sent), count)
        approve.assert_not_awaited()

    async def test_reject_unapproved_and_modified_preview(self):
        await self.prepare()
        for token in (None, '0'*64):
            with self.assertRaisesRegex(Rejected, 'approval_required'):
                await self.transfer(AsyncMock(return_value=token))
        self.changed_copy = True
        approve = AsyncMock()
        with self.assertRaisesRegex(Rejected, 'changed'):
            await self.transfer(approve)
        approve.assert_not_awaited()
        self.assertFalse(self.final.exists())
        self.assertEqual([args['preview'] for tool, args in self.sent if tool == 'transfer_webp_metadata'],
                         [True, True, True])
        self.assertEqual(self.stage.read_bytes(), b'staged')
        self.assertEqual(self.original.read_bytes(), b'source')
