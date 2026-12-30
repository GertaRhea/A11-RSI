"""Memory retrieval and real Agent stage recovery without network calls."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from agent_checkpoint import checkpoint, restore
from week2_agent import TaskAgent, arguments, fingerprint
from task_config import TaskConfig
from runner import agent_command, freeze
from io_utils import read, write

PROJECT = Path(os.environ['A11_TEST_PROJECT'])


class MemoryCheckpointTests(unittest.TestCase):
    def setup_agent(self, output, enabled=True, mode='greedy'):
        config = PROJECT/'tasks/nomad/task_formal_v01.json'
        argv = ['agent', '--mode', mode, '--task-config', str(config), '--output', str(output),
                '--max-calls', '3', '--model-config', str(PROJECT/'models/formal_profile_v01.json'),
                '--memory' if enabled else '--no-memory', '--no-langsmith',
                '--candidate-threads', '2', '--candidate-timeout-seconds', '900']
        with patch('sys.argv', argv):
            args = arguments()
        args.memory_exclude_competitions = ['detecting-insults-in-social-commentary',
                                            'nomad2018-predict-transparent-conductors']
        task = TaskConfig.load(config)
        agent = TaskAgent(args, '', task.protected_files(args.trial, args.prompt), task)
        return args, agent

    def snapshot(self, out, args, agent, state, phase):
        write(out/'config.json', {
            **{k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()},
            'source_sha256': agent.source_hashes, 'memory':agent.memory.report})
        write(out/'memory_context.json', {**agent.memory.report,'injected_text':agent.memory.text})
        write(out/'summary.json', {'total_seconds':10,'history':state['history'],
                                  'model_calls':state['calls'],'best':state['best']})
        checkpoint(out,state,phase)

    def test_memory_command_passes_flags_and_control_omits_injection(self):
        args=SimpleNamespace(max_calls=30,hours=4,memory=True,
                             memory_top_k=2,memory_max_chars=2400,
                             memory_exclude_competitions=['nomad2018-predict-transparent-conductors'])
        task=SimpleNamespace(path=Path('config'))
        cmd=agent_command(PROJECT,'greedy',task,Path('trial'),Path('prompt'),Path('out'),args,True)
        for flag in ['--memory','--memory-top-k','--memory-max-chars','--memory-exclude-competitions','--resume']:
            self.assertIn(flag,cmd)
        args.memory=False
        cmd=agent_command(PROJECT,'greedy',task,Path('trial'),Path('prompt'),Path('out'),args)
        self.assertIn('--no-memory',cmd)
        self.assertNotIn('--memory-bank',cmd)

    def test_on_and_off_recover_each_stage_including_unknown_last_request(self):
        for enabled in [False,True]:
            for mode in ['greedy','tree']:
                for phase in ['generate','execute','evaluate']:
                    with self.subTest(enabled=enabled,mode=mode,phase=phase), tempfile.TemporaryDirectory() as tmp:
                        out=Path(tmp)
                        args,agent=self.setup_agent(out,enabled,mode)
                        if enabled:
                            self.assertTrue(agent.memory.report['selected_ids'])
                            for item in agent.memory.report['selected']:
                                self.assertTrue(set(item['source_competitions']) <=
                                                {'spooky-author-identification','leaf-classification'})
                        else:
                            self.assertEqual(agent.memory.text,'')
                        attempt=out/'attempt-001'
                        attempt.mkdir()
                        (attempt/'solve.py').write_text('print("fixed candidate")')
                        state={'calls':1,'history':[],'best':None,
                               'latest':{'directory':str(attempt),'attempt':1,'status':'generated'}}
                        if phase=='execute':
                            (attempt/'predictions').mkdir()
                            (attempt/'predictions/partial').write_text('partial')
                        self.snapshot(out,args,agent,state,phase)
                        if phase=='generate':
                            write(out/'attempt-002/model_requests.json',{'status':'started','request_attempts':1})
                        args2,agent2=self.setup_agent(out,enabled,mode)
                        recovered,next_phase=restore(args2,agent2,fingerprint)
                        self.assertEqual(next_phase,'evaluate' if phase=='generate' else phase)
                        self.assertEqual(recovered['calls'],2 if phase=='generate' else 1)
                        if phase=='generate':
                            self.assertTrue(recovered['latest']['request_outcome_uncertain'])
                        if phase=='execute':
                            self.assertFalse((attempt/'predictions').exists())
                            self.assertTrue(list((out/'resume_history').rglob('partial')))

    def test_changed_retrieval_setting_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            args,agent=self.setup_agent(out)
            state={'calls':0,'latest':{},'history':[],'best':None}
            self.snapshot(out,args,agent,state,'generate')
            args.memory_top_k=1
            with self.assertRaisesRegex(ValueError,'memory_top_k'):
                restore(args,agent,fingerprint)

    def test_changed_memory_text_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            args,agent=self.setup_agent(out)
            self.snapshot(out,args,agent,{'calls':0,'latest':{},'history':[],'best':None},'generate')
            agent.memory.text += 'changed'
            with self.assertRaisesRegex(ValueError,'memory'):
                restore(args,agent,fingerprint)

    def test_preflight_records_the_same_retrieval_as_agent(self):
        from runner import preflight
        for task_name in ['insults', 'nomad']:
            for enabled in [False, True]:
                with self.subTest(task=task_name, memory=enabled):
                    args=SimpleNamespace(memory=enabled,memory_top_k=3,memory_max_chars=3000,
                                         memory_exclude_competitions=[
                                             'detecting-insults-in-social-commentary',
                                             'nomad2018-predict-transparent-conductors'])
                    with patch('runner.platform.system',return_value='Linux'), \
                         patch('runner.platform.machine',return_value='x86_64'), \
                         patch('runner.gpu_sample',return_value={'returncode':0,'gpu_rows':'0,fake GPU'}):
                        task,trial,prompt,profile,env=preflight(
                            PROJECT, {'task':task_name}, PROJECT, 30,4,2,900,args)
                    self.assertEqual(env['limits']['memory'],enabled)
                    if enabled:
                        self.assertTrue(env['memory_files_sha256'])
                        self.assertTrue(env['memory_context']['selected_ids'])
                        self.assertIn('<cross_competition_memory>',env['memory_context']['injected_text'])
                    else:
                        self.assertEqual(env['memory_files_sha256'],{})
                        self.assertEqual(env['memory_context']['injected_text'],'')

    def test_memory_bank_change_fails_before_resume(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            bank=out/'bank'
            shutil.copytree(PROJECT/'memory/distilled_v1', bank)
            args,old=self.setup_agent(out)
            args.memory_bank=bank/'bank.json'
            agent=TaskAgent(args,'',[],old.task)
            self.snapshot(out,args,agent,{'calls':0,'latest':{},'history':[],'best':None},'generate')
            data=json.loads(args.memory_bank.read_text(encoding='utf-8'))
            data['version']='changed'
            write(args.memory_bank,data)
            new_agent=TaskAgent(args,'',[],old.task)
            with self.assertRaisesRegex(ValueError,'Protected'):
                restore(args,new_agent,fingerprint)

    def test_resumed_group_replaces_stale_freeze_using_development_only(self):
        class Task:
            metric_key='dev_auc'
            settings={'metric':{'lower_is_better':False},
                      'outputs':[{'file':'submission.csv'},{'file':'dev_predictions.csv'}]}
            def evaluate(self,trial,pred):
                return {'dev_auc':float((pred/'submission.csv').read_text())}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for n,value in [(1,0.6),(2,0.8)]:
                attempt=root/'raw'/f'attempt-{n}'
                pred=attempt/'predictions'
                pred.mkdir(parents=True)
                for name in ('submission.csv','dev_predictions.csv'):
                    (pred/name).write_text(str(value))
                write(attempt/'result.json',{'status':'valid','dev_auc':value,
                                            'directory':str(attempt)})
                result=freeze(root,Task(),root)
                self.assertEqual(result['dev_metric'],value)
            self.assertTrue(list((root/'freeze_history').rglob('frozen.json')))


if __name__ == '__main__':
    unittest.main()
