"""Offline harness checks. No gateway or task dependencies needed."""

import json
import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from agent.guidance import prompt
from agent.main import context, record
from agent.workspace import run, snapshot, task_env


class HarnessTests(unittest.TestCase):
    def test_workspace_bounded_and_exclusions(self):
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            Path('main.py').write_text('pass\n' * 12000)
            Path('.env').write_text('omit-me')
            Path('credentials.json').write_text('omit-me')
            Path('link.py').symlink_to('.env')
            Path('target').mkdir()
            Path('target/no.py').write_text('omit-me')
            data = snapshot('edit main.py', budget=500)
            self.assertIn('[partial]', data)
            self.assertNotIn('omit-me', data)
            self.assertLess(len(data), 800)

    def test_env(self):
        with patch.dict(os.environ, {'VIRTUAL_ENV': '/agent', 'PATH': '/agent/bin:/usr/bin',
                                     'GATEWAY_API_KEY': 'dummy', 'KUBECONFIG': 'keep'}):
            env = task_env()
            self.assertEqual(env['PATH'], '/usr/bin')
            self.assertEqual(env['KUBECONFIG'], 'keep')
            self.assertNotIn('GATEWAY_API_KEY', env)
            self.assertNotIn('VIRTUAL_ENV', env)

    def test_detect_live_overrides(self):
        from agent.cluster import changed_keys
        declared = {'data': {'a': 'disk', 'b': 'stable', 'old': 'delete'}}
        actual = {'data': {'a': 'live', 'b': 'stable', 'new': 'add'}}
        self.assertEqual(changed_keys(declared, actual), ['data.a', 'data.new', 'data.old'])
        self.assertEqual(changed_keys(actual, actual), [])

    def test_multi_object_manifests(self):
        from agent.cluster import objects
        entries = [{'kind': 'ConfigMap'}, {'kind': 'Service'}]
        for raw in ('\n'.join(map(json.dumps, entries)), json.dumps({'kind': 'List', 'items': entries})):
            self.assertEqual(list(objects(raw)), entries)

    def test_commands(self):
        self.assertEqual(run('false | true'), 'exit=1\n')
        self.assertIn('exit=timeout', run('sleep 3', timeout=0.1))
        result = run('echo start; seq 500; echo end >&2; exit 2', limit=100)
        self.assertTrue(result.startswith('exit=2\nstart'))
        self.assertTrue(result.endswith('end'))
        self.assertIn('omitted', result)
        self.assertLess(len(result), 150)

    def test_routing(self):
        self.assertIn('authoritative', prompt('Migrate an existing database', ''))
        self.assertIn('DagBag', prompt('Fix scheduler', 'from airflow import DAG'))
        self.assertNotIn('DagBag', prompt('Fix CSV', 'sample.csv'))

    def test_context_retains_full_trace(self):
        messages = [{'role': 'tool', 'content': 'x' * 4000, 'tool_call_id': str(i)} for i in range(8)]
        reduced = context(messages)
        self.assertLess(len(reduced[0]['content']), 1000)
        self.assertEqual(reduced[-1], messages[-1])
        self.assertEqual(reduced[0]['tool_call_id'], '0')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'logs/messages.json'
            with patch.dict(os.environ, {'TRAJECTORY_PATH': str(path)}):
                record(messages)
            self.assertEqual(json.loads(path.read_text())['messages'], messages)
            self.assertEqual(len(messages[0]['content']), 4000)

    def test_priority_and_shell_failure(self):
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            for i in range(20):
                Path(f'part{i:02}').mkdir()
            Path('part19/entry.py').write_text('# read this first')
            self.assertIn('read this first', snapshot('edit part19/entry.py'))
        self.assertEqual(run('false; echo hidden'), 'exit=1\n')
        self.assertNotIn('ledger movements', prompt('normalize exports', 'refunded'))

    def test_review_requires_fresh_check(self):
        from agent.main import main
        from unittest.mock import Mock
        from types import SimpleNamespace
        from contextlib import redirect_stdout
        from io import StringIO
        def reply(cmd=None):
            call = SimpleNamespace(function=SimpleNamespace(arguments=json.dumps({'command': cmd})), id='x')
            msg = Mock(tool_calls=[call] if cmd else [], content='' if cmd else 'done')
            msg.model_dump.return_value = {'role':'assistant', 'content':msg.content}
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason='stop')], usage=None)
        for last, expected in [('pwd', 1), ('test -s result.txt', 0)]:
            with tempfile.TemporaryDirectory() as folder, chdir(folder), patch('agent.main.OpenAI') as client, \
                    patch.dict(os.environ, {'GATEWAY_URL':'local', 'GATEWAY_API_KEY':'dummy'}), \
                    patch('sys.argv', ['agent','--instruction','Write result.txt and verify']), redirect_stdout(StringIO()):
                client.return_value.chat.completions.create.side_effect = [
                    reply('echo data > result.txt'), reply(), reply(), reply(last), reply(), reply(), reply()]
                self.assertEqual(main(), expected)

    def test_scans_more_than_first_screen(self):
        from agent.workspace import profile
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            table = Path('input.csv')
            table.write_text('shop;timestamp;amount\n' + 'A;2025-01-03T03:04:05Z;0\n' * 150 +
                             'B;2025-10-25T02:11:23+02:00;\n')
            summary = profile(table)
            self.assertIn("('B', 1)", summary)
            self.assertIn("('+02:00', 1)", summary)
            self.assertIn('amount: distinct=2 blank=1', summary)
            table.write_text('city,password\nA,example\n')
            self.assertEqual(profile(table), '')

    def test_volume_comparison_is_path_independent(self):
        from agent.storage import fingerprint
        import shutil
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            root, copy = Path('before'), Path('after')
            (root / 'nested').mkdir(parents=True)
            (root / 'nested/.data').write_bytes(b'42')
            (root / 'visible').write_bytes(b'0')
            (root / 'link').symlink_to('/nonexistent/ignored')
            shutil.copytree(root, copy, symlinks=True)
            self.assertIn('regular_files=2 bytes=3', fingerprint(root))
            self.assertEqual(fingerprint(root), fingerprint(copy))
            (copy / 'nested/.data').write_bytes(b'24')
            self.assertNotEqual(fingerprint(root), fingerprint(copy))
            self.assertIn('too large', fingerprint(root, max_bytes=1))

    def test_distinguishes_requested_and_actual_capacity(self):
        from agent.storage import describe
        items = [
            {'kind': 'PersistentVolumeClaim', 'metadata': {'name': 'work'},
             'spec': {'volumeName': 'pv1', 'storageClassName': 'local',
                      'resources': {'requests': {'storage': '20Gi'}}},
             'status': {'phase': 'Bound', 'capacity': {'storage': '10Gi'}}},
            {'kind': 'PersistentVolume', 'metadata': {'name': 'pv1'},
             'spec': {'hostPath': {'path': '/mnt/data'}, 'persistentVolumeReclaimPolicy': 'Delete'}},
            {'kind': 'StorageClass', 'metadata': {'name': 'local'}, 'provisioner': 'local'},
        ]
        summary = describe(items)
        for field in ('request=20Gi', '10Gi', 'reclaim=Delete', 'False', '/mnt/data'):
            self.assertIn(field, summary)

    def test_exploration_is_not_proof(self):
        from agent.main import is_check
        for command in ('pwd', 'git status', 'cat app.py', 'python --version', 'ls -la'):
            self.assertFalse(is_check(command), command)
        for command in ('pytest -q', 'diff -qr before after', 'test -s out', 'python check.py'):
            self.assertTrue(is_check(command), command)

    def test_reviewer_sees_current_state_without_solver_conclusion(self):
        from agent.main import review_request
        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            Path('main.py').write_text('value = 321')
            trace = [{'role': 'tool', 'content': 'exit=0\n4 rows'},
                     {'role': 'assistant', 'content': 'Everything is perfect'}]
            request = review_request('Compute totals', 'value = 123', trace, ['wc -l report'])
            for evidence in ('Compute totals', 'value = 321', 'value = 123', '4 rows'):
                self.assertIn(evidence, request)
            self.assertNotIn('Everything is perfect', request)
