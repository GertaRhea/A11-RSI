import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from io_utils import read, write, checked_copy, candidate_env
from runner import requests_in, choose_best, freeze, launch, run_group
from report import metric_gap, beat_ratio, collect


class KitTests(unittest.TestCase):
    def test_credentials_scrubbed(self):
        env = candidate_env({'LANXIONG_API_KEY':'x', 'LANGSMITH_API_KEY':'y',
            'AWS_SECRET_ACCESS_KEY':'z', 'PATH':'/usr/bin', 'HOME':'/tmp/home'})
        self.assertEqual(env, {'PATH':'/usr/bin', 'HOME':'/tmp/home'})

    def test_copy_never_overwrites(self):
        with tempfile.TemporaryDirectory() as td:
            a,b = Path(td)/'a',Path(td)/'b'
            a.write_text('one'); b.write_text('two')
            with self.assertRaises(ValueError): checked_copy(a,b)
            self.assertEqual(b.read_text(),'two')

    def test_uncertain_request_consumes_budget(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'attempt-001'
            write(p/'model_requests.json', {'request_attempts':1,'status':'started'})
            rows=requests_in(td)
            self.assertEqual(sum(r['request_attempts'] for r in rows),1)
            self.assertTrue(rows[0]['outcome_uncertain'])
            self.assertIsNone(rows[0]['output_tokens'])

    def test_selection_never_uses_hidden_metric(self):
        with tempfile.TemporaryDirectory() as td:
            for n,value,hidden in [(1,.4,.01),(2,.3,.8)]:
                p=Path(td)/str(n)
                write(p/'result.json', {'status':'valid','dev_loss':value,'hidden_loss':hidden,'attempt':n})
            self.assertEqual(choose_best(td,True,'dev_loss')['attempt'],2)

    def test_freeze_regrades_and_detects_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td); attempt=p/'raw/agent/attempt-001'; pred=attempt/'predictions'
            pred.mkdir(parents=True)
            (pred/'submission.csv').write_text('id,p\n1,0.5\n')
            (pred/'dev_predictions.csv').write_text('id,p\n2,0.5\n')
            write(attempt/'result.json',{'status':'valid','dev_auc':.6,'directory':str(attempt)})
            class Task:
                metric_key='dev_auc'
                settings={'metric':{'lower_is_better':False},'outputs':[
                    {'file':'submission.csv'},{'file':'dev_predictions.csv'}]}
                def evaluate(self,*a): return {'dev_auc':.6}
            f=freeze(p,Task(),p)
            self.assertTrue(f['valid_final'])
            self.assertFalse(f['hidden_labels_loaded'])
            (p/'final/submission.csv').write_text('modified')
            with self.assertRaises(ValueError): freeze(p,Task(),p)

    def test_gap_direction_and_ties(self):
        self.assertAlmostEqual(metric_gap(.32,.38,True),.06)
        self.assertAlmostEqual(metric_gap(.94,.90,False),.04)
        self.assertEqual(beat_ratio(.5,[.4,.5,.6],False),.5)
        self.assertEqual(beat_ratio(.5,[.4,.5,.6],True),.5)

    def test_deadline_stops_process(self):
        with tempfile.TemporaryDirectory() as td:
            start=time.monotonic()
            r=launch([sys.executable,'-c','import time;time.sleep(10)'],
                     Path(td)/'log',start+.3,io.StringIO())
            self.assertEqual(r['reason'],'wall_budget_exhausted')
            self.assertLess(time.monotonic()-start,5)

    def test_missing_cells_are_not_silently_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            result=collect([p/'empty'],p/'out')
            self.assertEqual(read(p/'out/collection.json')['expected_cells'],15)
            self.assertTrue(all(r['valid_submission_rate'] is None for r in result))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux process-session test runs onsite')
    def test_deadline_kills_training_in_separate_session(self):
        with tempfile.TemporaryDirectory() as td:
            pidfile=Path(td)/'child.pid'
            code=('import subprocess,sys,time,pathlib; '
                  'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(20)"],start_new_session=True); '
                  f'pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); time.sleep(20)')
            r=launch([sys.executable,'-c',code],Path(td)/'log',time.monotonic()+1,io.StringIO())
            self.assertEqual(r['reason'],'wall_budget_exhausted')
            self.assertTrue(pidfile.exists())
            status=Path('/proc')/pidfile.read_text()/'status'
            if status.exists(): self.assertIn('Z (zombie)',status.read_text())

    def test_duplicate_archives_deduplicated(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            g={'run_id':'run1','task':'spooky','strategy':'greedy','repeat':1,
               'protocol':{'hours':4,'max_calls':10},'model_profile_sha256':'a',
               'actual_api_cost':None,'gpu_allocated_hours':1,'timing_complete':True}
            write(p/'in1/run/group_result.json',g)
            write(p/'in2/run/group_result.json',g)
            collect([p/'in1',p/'in2'],p/'out')
            self.assertEqual(read(p/'out/collection.json')['received_cells'],1)

    def test_three_group_execution_and_completed_skip_without_api(self):
        from types import SimpleNamespace
        fake='''import argparse,json,pathlib
p=argparse.ArgumentParser();p.add_argument('--output');p.add_argument('--max-calls',type=int);a,_=p.parse_known_args()
root=pathlib.Path(a.output);root.mkdir(parents=True)
for n in range(1,a.max_calls+1):
 d=root/('attempt-%03d'%n);o=d/'predictions';o.mkdir(parents=True)
 for name in ['submission.csv','dev_predictions.csv']:(o/name).write_text('id,p\\n1,0.5\\n')
 (d/'model_requests.json').write_text(json.dumps({'request_attempts':1,'status':'response_received'}))
 (d/'normalized_response.json').write_text(json.dumps({'input_tokens':2,'output_tokens':3,'reasoning_tokens':1}))
 (d/'result.json').write_text(json.dumps({'status':'valid','dev_auc':.7,'directory':str(d),'attempt':n}))
'''
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);project=p/'project';project.mkdir()
            (project/'week2_agent.py').write_text(fake)
            prompt=p/'prompt.txt';prompt.write_text('test')
            class Task:
                path=p/'task.json'
                metric_key='dev_auc'
                settings={'id':'test','metric':{'lower_is_better':False},'outputs':[
                    {'file':'submission.csv'},{'file':'dev_predictions.csv'}]}
                def evaluate(self,*a):return {'dev_auc':.7}
            args=SimpleNamespace(max_calls=2,hours=.001,repeat=1,
                                 machine={'machine_id':'TEST','task':'test'})
            env={'limits':{'hours':.001,'max_calls':2},'model_profile_sha256':'fake','agent_source_sha256':'fake'}
            for strategy in ['independent','greedy','tree']:
                job=p/strategy
                result=run_group(project,job,strategy,args,Task(),p,prompt,env)
                self.assertEqual(result['generation_requests'],2)
                self.assertTrue(result['final_valid_dev'])
                self.assertEqual(run_group(project,job,strategy,args,Task(),p,prompt,env),result)


if __name__ == '__main__': unittest.main()
