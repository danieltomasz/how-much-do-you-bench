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
