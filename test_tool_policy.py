"""Host policies apply to the actual server and every nested tool call."""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from host import Host, Manifest, Step, _diagnostics, contract
from intake import Rejected
from tool_policy import ALLOWED, REGISTRY


class Policies(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        info = NS(protocol_version='p', server_info=NS(version='1'))
        self.desc = NS(input_schema={'type': 'object', 'properties': {}}, output_schema=None)
        self.session = NS(call_tool=AsyncMock(return_value=NS(is_error=False, structured_content={})))
        self.clients = {s: (self.session, dict.fromkeys(tools, self.desc), info)
                        for s, tools in ALLOWED.items()}

    def test_fleet_coverage(self):
        self.assertEqual({k: len(v) for k, v in ALLOWED.items()}, {
            'archive': 17, 'ffmpeg': 20, 'metadata': 32, 'gpx': 14,
            'mbox': 8, 'pandoc': 3, 'vips': 32})
        for (server, tool), policy in REGISTRY.items():
            self.assertEqual(contract(self.clients, server, tool)[0], '1')
            self.assertGreater(policy.timeout_seconds, 60)
            self.assertIn(policy.effect, ('read', 'preview', 'write'))
        self.assertFalse(REGISTRY['metadata', 'largest_files'].retryable)
        for tool in ('inventory_suffixes', 'verify_metadata_record', 'preserve_metadata'):
            policy = REGISTRY['metadata', tool]
            self.assertTrue(policy.private)
            self.assertEqual(policy.effect, 'preview' if tool == 'preserve_metadata' else 'read')
            self.assertEqual(policy.retryable, tool != 'preserve_metadata')
        self.assertTrue(REGISTRY['gpx', 'aggregate_gpx'].retryable)
        self.assertFalse(REGISTRY['vips', 'resize_image'].retryable)
        self.assertTrue(REGISTRY['mbox', 'export_review_index'].private)
        _, tools, info = self.clients['mbox']
        tools['future'] = self.desc
        report = _diagnostics('mbox', tools, info, {}, None)
        self.assertEqual(report['unclassified'], ['future'])
        for t in ('future', 'resize_image'):
            with self.assertRaisesRegex(Rejected, 'unapproved_tool'):
                contract(self.clients, 'mbox', t)

    async def test_operation_deadlines(self):
        host = Host(self.clients, {}, {}, self.state, call_timeouts={('vips', 'resize_image'): 130})
        with patch('host.asyncio.wait_for', wraps=asyncio.wait_for) as wait:
            await host.call('mbox', 'export_review_index')
            self.assertEqual(wait.call_args.args[1], 86400)
            await host.call('vips', 'resize_image')
            self.assertEqual(wait.call_args.args[1], 130)
        self.assertNotEqual(host.snapshot, Host(self.clients, {}, {}, self.state).snapshot)
        for value in (0, -1, True, 604801):
            with self.assertRaisesRegex(Rejected, 'invalid_call_timeout'):
                Host(self.clients, {}, {}, self.state, call_timeouts={('vips', 'get_info'): value})

    async def test_nested_call_cannot_retry_a_write(self):
        host = Host(self.clients, {}, {}, self.state)
        step = Step(id='scan', depends=[], server='vips', tool='get_info', retries=1,
                    version='1', schema_digest=contract(self.clients, 'vips', 'get_info')[1],
                    inputs=[], role='check')
        plan = Manifest(steps=[step], artifacts={}, policy_digest=host.policy)
        with self.assertRaisesRegex(Rejected, 'non_idempotent'):
            host.plan(plan.model_copy(update={'steps': [step.model_copy(update={'tool': 'resize_image'})]}))

        async def compound(h, s, refs):
            await h.call('vips', 'resize_image')
            return []

        self.assertEqual(await host.run(plan, {'scan': compound}), {'scan': 'failed'})
        self.session.call_tool.assert_not_called()
        await host.call('vips', 'resize_image')
        self.session.call_tool.assert_awaited_once()

    async def test_read_can_retry_after_timeout(self):
        host = Host(self.clients, {}, {}, self.state)
        step = Step(id='scan', depends=[], server='vips', tool='get_info', retries=1,
                    version='1', schema_digest=contract(self.clients, 'vips', 'get_info')[1],
                    inputs=[], role='check')
        plan = Manifest(steps=[step], artifacts={}, policy_digest=host.policy)
        self.session.call_tool.side_effect = [TimeoutError(), NS(is_error=False, structured_content={})]

        async def scan(h, s, refs):
            await h.call(s.server, s.tool)
            return []

        self.assertEqual(await host.run(plan, {'scan': scan}), {'scan': 'verified'})
        self.assertEqual(self.session.call_tool.await_count, 2)

    async def test_structured_pandoc_failure(self):
        self.session.call_tool.return_value.structured_content = {'result': 'Error: conversion failed'}
        with self.assertRaisesRegex(Rejected, 'conversion_failed'):
            await Host(self.clients, {}, {}, self.state).call('pandoc', 'pandoc_convert')
