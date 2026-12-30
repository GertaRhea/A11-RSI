import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('v06_retrieval_test', ROOT/'common/cross_memory.py')
memory = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = memory
spec.loader.exec_module(memory)
BANK = ROOT/'memory/distilled_v1/bank.json'


class DistilledMemoryTests(unittest.TestCase):
    def retrieve(self, target, tags, **kwargs):
        return memory.retrieve(BANK, SimpleNamespace(settings={'id':target, 'memory_tags':tags}), **kwargs)

    def test_bank_has_all_eleven_and_verified_evidence(self):
        bank = json.loads(BANK.read_text(encoding='utf-8'))
        self.assertEqual(len(bank['entries']), 11)
        for entry in bank['entries']:
            self.assertEqual(memory.sha(BANK.parent/entry['evidence']['file']), entry['evidence']['sha256'])

    def test_nomad_gets_only_generic_engineering(self):
        result = self.retrieve('nomad2018-predict-transparent-conductors', ['tabular','regression','cpu'])
        self.assertTrue(result.report['selected'])
        bank = {e['id']:e for e in json.loads(BANK.read_text(encoding='utf-8'))['entries']}
        for entry in result.report['selected']:
            self.assertTrue(bank[entry['id']]['retrieval_constraints'].get('generic_engineering'))
        self.assertTrue(any(e['reason']=='incompatible_task_type' for e in result.report['skipped']))

    def test_insults_gets_text_model_and_character_limit(self):
        result = self.retrieve('detecting-insults-in-social-commentary', ['text','classification','probability_output'])
        self.assertTrue(any(e['kind']=='model_observation' for e in result.report['selected']))
        self.assertLessEqual(len(result.text),3000)
        self.assertLessEqual(len(result.report['selected']),3)

    def test_target_and_global_source_exclusions(self):
        result=self.retrieve('heldout', ['text','classification'], excluded_competitions=['spooky-author-identification','leaf-classification'])
        self.assertEqual(result.text,'')

    def test_duplicate_truncation_experience_not_repeated(self):
        result=self.retrieve('regression-target',['regression','tabular','budget','thinking'],max_chars=10000)
        ids={x['id'] for x in result.report['selected']}
        self.assertFalse({'llm-339fa5a7d5ba3a33','llm-40ec2bd1ab5b42a9'} <= ids)


if __name__=='__main__':
    unittest.main()
