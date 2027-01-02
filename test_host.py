"""MCP-19 reproducible contract, receipt, cancellation and invalidation checks."""
import os
from types import SimpleNamespace
from unittest.mock import patch
from unittest import IsolatedAsyncioTestCase
import tempfile
from pathlib import Path

from host import Host, Step, Manifest, contract, artifact
from intake import Rejected


class Coordinator(IsolatedAsyncioTestCase):
    def test_receipt_replacement_reuses_one_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            host = Host({}, {'job': root}, {}, root / 'state.json')
            host.save()
            host.receipts = {'one': {'status': 'verified'}}
            attempted = []
            replace = os.replace

            def sharing_violation(staged, destination):
                attempted.append((staged, destination, Path(staged).read_bytes()))
                if len(attempted) < 3:
                    self.assertEqual(destination.read_bytes(), b'{}')
                    error = PermissionError()
                    error.winerror = 5 if len(attempted) == 1 else 32
                    raise error
                replace(staged, destination)

            with patch('host.os.replace', side_effect=sharing_violation):
                host.save()
            self.assertEqual(len(attempted), 3)
            self.assertEqual(len(set(attempted)), 1)
            self.assertEqual(Host({}, host.roots, {}, host.state).receipts, host.receipts)

    def test_state_replacement_stops_on_persistent_or_other_errors(self):
        for code, count in ((5, 7), (32, 7), (123, 1), (None, 1)):
            error = PermissionError()
            if code:
                error.winerror = code
            with self.subTest(code=code), patch('host.os.replace', side_effect=error) as replace:
                with patch('host.time.sleep') as wait, self.assertRaises(PermissionError):
                    Host.replace_state('staged', 'destination')
                self.assertEqual(replace.call_count, count)
                self.assertEqual(wait.call_count, count - 1)
                self.assertLessEqual(sum(c.args[0] for c in wait.call_args_list), 0.32)

    async def test_mcp_19(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            state = root / 'state.json'
            roots = {'job': root}
            desc = SimpleNamespace(input_schema={}, output_schema={})
            info = SimpleNamespace(server_info=SimpleNamespace(version='1'), protocol_version='test')
            clients = {'metadata': (None, {'inspect_file': desc}, info)}
            host = Host(clients, roots, {}, state)
            step = Step(id='one', server='metadata', tool='inspect_file', depends=[], role='check',
                        inputs=[], version='1', schema_digest=contract(clients, 'metadata', 'inspect_file')[1])
            two = step.model_copy(update={'id': 'two', 'depends': ['one'], 'inputs': ['one']})
            optional = Step(id='extra', server='ffmpeg', tool='probe', version='absent', inputs=[],
                            schema_digest='absent', depends=[], role='probe', condition='if_available')
            plan = Manifest(steps=[step, two, optional], artifacts={}, policy_digest=host.policy)
            plan = Manifest.model_validate_json(plan.model_dump_json())
            calls = []

            async def run(h, s, refs):
                calls.append(s.id)
                with (root / s.id).open('xb') as f:
                    f.write(b'fixture')
                if s.id == 'one':
                    h.cancel()
                return [artifact(roots, 'job', s.id, 'text/plain', s.id, 'fixture')]

            handlers = dict.fromkeys(('one', 'two', 'extra'), run)
            await host.run(plan, handlers, dry_run=True)
            self.assertFalse(state.exists())
            self.assertEqual(await host.run(plan, handlers), {'one': 'verified'})
            resumed = Host(clients, roots, {}, state)
            self.assertEqual((await resumed.run(plan, handlers))['extra'], 'skipped')
            self.assertEqual(calls, ['one', 'two'])
            resumed.verify()
            with self.assertRaisesRegex(Rejected, 'policy_changed'):
                Host(clients, roots, {'new': True}, state).plan(plan)
            desc.input_schema = {'required': ['new']}
            with self.assertRaisesRegex(Rejected, 'contract_changed'):
                resumed.plan(plan)
            (root / 'one').write_text('changed')
            with self.assertRaisesRegex(Rejected, 'changed'):
                resumed.verify()
