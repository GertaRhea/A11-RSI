import json
from pathlib import Path
import tempfile
import unittest
from collect_memory import collect
from io_utils import write


class PairedCollectionTests(unittest.TestCase):
    def group(self, root, enabled, hours=4):
        path=root/('on' if enabled else 'off')/'group_result.json'
        write(path,{'run_id':'run-'+str(enabled),'task':'insults','repeat':1,
            'protocol':{'memory':enabled,'memory_bank_sha256':'bank' if enabled else None,'hours':hours},
            'model_profile_sha256':'model','agent_source_sha256':'agent','dev_metric':0.9,'actual_api_cost':None})
        return path

    def test_accepts_paired_memory_switch_and_preserves_unknown_cost(self):
        with tempfile.TemporaryDirectory() as td:
            r=Path(td);self.group(r,False);self.group(r,True)
            result=collect([r],r/'out')
            self.assertEqual(result['received_groups'],2)
            self.assertEqual(result['incomplete_pairs'],0)
            rows=json.loads((r/'out/memory_results.json').read_text(encoding='utf-8'))['rows']
            self.assertTrue(all(x['actual_api_cost'] is None and x['hidden_score'] is None for x in rows))

    def test_rejects_different_budgets(self):
        with tempfile.TemporaryDirectory() as td:
            r=Path(td);self.group(r,False);self.group(r,True,hours=2)
            with self.assertRaisesRegex(ValueError,'Unmatched'):
                collect([r],r/'out')

    def test_missing_arm_is_reported_not_filled_as_failure(self):
        with tempfile.TemporaryDirectory() as td:
            r=Path(td);self.group(r,False)
            self.assertEqual(collect([r],r/'out')['incomplete_pairs'],1)
