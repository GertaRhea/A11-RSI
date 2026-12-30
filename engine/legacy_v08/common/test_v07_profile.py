"""Exercise the actual profile -> Agent args -> provider request without HTTP."""
import argparse
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from model_backends.base import ModelProfile
from model_backends.langchain_chat import LangChainBackend
from week2_agent import arguments

ROOT = Path(__file__).resolve().parent.parent
PROJECT = Path(os.environ['A11_TEST_PROJECT'])


class OutputBudgetTests(unittest.TestCase):
    def test_agent_and_backend_receive_65536(self):
        profile = PROJECT/'models/formal_profile_v01.json'
        with patch('sys.argv', ['agent', '--mode', 'greedy', '--task-config', str(PROJECT/'tasks/insults/task_formal_v01.json'),
                               '--output', 'unused-offline-test', '--model-config', str(profile), '--no-langsmith']):
            args = arguments()
        self.assertEqual(args.max_output_tokens, 65536)
        self.assertEqual(args.context, 131072)
        backend = LangChainBackend(args, ModelProfile.load(profile))
        request = backend.request('Offline parameter check')
        params = request['effective_parameters']
        self.assertEqual(params['max_tokens'], 65536)
        self.assertEqual(params['timeout'], 600)
        self.assertEqual(params['extra_body'], {'thinking': {'type': 'enabled'}})
        self.assertEqual(params['max_retries'], 0)
        self.assertEqual(params['model'], 'deepseek-flash')
        self.assertNotIn('context', params)
        self.assertIsNone(backend.model)

    def test_installed_profile_matches_release(self):
        release = json.loads((ROOT/'profile_official.json').read_text(encoding='utf-8'))
        installed = json.loads((PROJECT/'models/formal_profile_v01.json').read_text(encoding='utf-8'))
        self.assertEqual(release, installed)


if __name__ == '__main__':
    unittest.main()
