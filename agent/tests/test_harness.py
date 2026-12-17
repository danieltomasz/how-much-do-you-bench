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
