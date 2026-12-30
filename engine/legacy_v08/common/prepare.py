"""Build a NEW work copy; never edits restored/frozen source or records."""
import argparse
import csv
import hashlib
import json
import os
import shutil
from pathlib import Path

from io_utils import read, write, sha, checked_copy


SOURCE_REL = Path('01_PROJECTS/snapshots/20261203_evening_v01/api_agent')


def csv_info(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.reader(stream)
        header = next(reader)
        return {'columns': header, 'rows': sum(1 for _ in reader)}


def make_prompt(task, trial):
    task_id = task['id']
    infos = {n: csv_info(trial / 'agent_task' / n)
             for n in task['input_files'] if n.endswith('.csv')}
    outputs = '\n'.join('- ' + x['file'] + ': ' + ','.join(x['columns']) +
                        '; 行顺序来自 ' + x['ids_from'] for x in task['outputs'])
    details = {
        'spooky-author-identification': '英文文本作者分类，作者为 EAP/HPL/MWS。词向量等特征拟合只用 train。',
        'leaf-classification': '使用 CSV 中的 192 个数值特征进行 99 类分类，species 为标签，id 不作特征。',
        'detecting-insults-in-social-commentary': '文本侮辱识别。训练标签 Insult。Comment 重复时应给出一致预测，保留所有行和原始 Date/Comment。',
        'nomad2018-predict-transparent-conductors': '双目标回归，只使用 CSV，未提供 geometry.xyz。指标是两目标各自 RMSLE 的平均；id 不作特征且不得跨分区连接。',
        'aerial-cactus-identification': '图像二分类，has_cactus 为标签。images.zip 内用图片 id 作为文件名，包含训练、开发及测试图像，只有 train.csv 含可用于训练的标签。可在当前工作目录解压图片。',
    }[task_id]
    return f'''你是完成 {task_id} 的机器学习工程 Agent。{details}
指标为 {task['metric']['name']}，{'越低越好' if task['metric']['lower_is_better'] else '越高越好'}。
运行环境为 Linux x86_64。本机 CPU/GPU/依赖版本由执行器提供，按实际可用资源选择模型。
整场策略组有四小时总预算，生成和训练均计时；每份脚本不再限制为120秒。首份尽早完成有效基线，后续可交叉验证、调参或集成，为预测和保存输出留时间。
可用已安装的 numpy/pandas/scikit-learn；若已安装且可用，可使用 torch/torchvision/Pillow。不要安装依赖，不联网下载数据、模型或题解。
生成一份完整 Python 脚本，接受 --data-dir 和 --output-dir。只读取 data-dir 中这些输入：{', '.join(task['input_files'])}。
训练及全部特征拟合只使用 train.csv，不使用开发或测试目标。不要读取任何原始备份、评分器、历史运行、私有标签或其他目录。
用同一拟合流程预测 dev 与 test。只向 output-dir 或当前工作目录写文件。以下两个输出缺一不可：
{outputs}
多分类各概率必须有限、非负且每行和为1；二分类单列为正类概率，取值在[0,1]；回归值必须有限且非负。所有 ID、行数、顺序及列顺序严格遵守模板。
输入摘要：{json.dumps(infos, ensure_ascii=False)}
本地验证由独立评分器完成。回复只包含一份完整脚本，方案作为简短代码注释，不输出大段解释。
'''


def install(backup, project, package, archive=None, model_profile=None):
    backup, project, package = map(Path, (backup, project, package))
    source = backup / SOURCE_REL
    if not source.is_dir():
        raise ValueError('Missing evening source snapshot: ' + str(source))
    receipt = backup / '00_INDEX/batches/A11_20261203_migration_v01/SAVE_VERIFIED.json'
    if read(receipt).get('status') != 'verified_on_experiment_disk':
        raise ValueError('Migration backup has no verified save receipt')
    if project.exists():
        if not (project / 'fivepc_install.json').exists():
            raise ValueError('Target already exists without this installer receipt')
        saved = read(project / 'fivepc_install.json')
        for relative, expected in saved['generated_sha256'].items():
            if sha(project / relative) != expected:
                raise ValueError('Installed formal code/config changed: ' + relative)
        if saved.get('version') != 'fivepc-memory-v07':
            raise ValueError('Existing formal project uses an older version; choose a fresh project path')
        for src, destination in [('week2_agent_v02.py', 'week2_agent.py'), ('process_control.py', 'process_control.py'), ('agent_checkpoint.py', 'agent_checkpoint.py'), ('cross_memory.py', 'cross_memory.py')]:
            if sha(package / src) != sha(project / destination):
                raise ValueError('Installed source differs from the release: ' + destination)
        if model_profile and read(model_profile) != read(project / 'models/formal_profile_v01.json'):
            raise ValueError('New profile requires a new A11_FORMAL_PROJECT directory')
        return saved
    source_agent_hash = sha(source / 'week2_agent.py')
    project.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, project, ignore=shutil.ignore_patterns(
        '.venv', '.venv.symlink.json', '__pycache__', '*.pyc', '.git'))
    # Add helper as an importable local package to the NEW source copy only.
    (project / 'fivepc').mkdir()
    for n in ['cactus_adapter.py', 'io_utils.py']:
        checked_copy(package / n, project / 'fivepc' / n)
    (project / 'fivepc/__init__.py').write_text('', encoding='utf-8')
    # Original caller structure/graph is preserved. Only deadline feedback and
    # candidate credential inheritance are changed in this new executor version.
    target = project / 'week2_agent.py'
    text = target.read_text(encoding='utf-8')
    old = 'prompt = self.prompt + self.memory.text'
    new = old + '''
        if os.environ.get("A11_FORMAL_DEADLINE"):
            left = max(0, float(os.environ["A11_FORMAL_DEADLINE"]) - perf_counter())
            prompt += f"\\n整场策略组现在剩余约 {left:.0f} 秒，训练与预测均计入。\\n"
'''
    if text.count(old) != 1:
        raise ValueError('Unsupported generator source version')
    text = text.replace(old, new)
    old = 'command, cwd=working, stdout=log, stderr=subprocess.STDOUT,'
    new = old + '''
                    env={k:v for k,v in os.environ.items()
                         if not re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH", k, re.I)},'''
    if text.count(old) != 1:
        raise ValueError('Unsupported candidate launcher source version')
    text=text.replace(old,new)
    old='print(json.dumps({"event": "generated", **candidate}, ensure_ascii=False), flush=True)'
    new='''if transport.get("status") == "request_failed":
            raise RuntimeError("API request failed; stop without implicit retry. Inspect model_requests.json")
        '''+old
    if text.count(old)!=1:
        raise ValueError('Unsupported request-ledger source version')
    baseline = text.replace(old, new)
    expected = 'a2302b71f58bd3b2383c37200559f8f3bc257cbc9a231f93b665cb32cee2831a'
    if hashlib.sha256(baseline.encode('utf-8')).hexdigest() != expected:
        raise ValueError('The backup does not rebuild the verified pre-limits Agent source')
    target.write_bytes((package / 'week2_agent_v02.py').read_bytes())
    checked_copy(package / 'process_control.py', project / 'process_control.py')
    (project / 'agent_checkpoint.py').write_bytes((package / 'agent_checkpoint.py').read_bytes())
    (project / 'cross_memory.py').write_bytes((package / 'cross_memory.py').read_bytes())
    frozen_bank = package.parent / 'memory/distilled_v1'
    for f in frozen_bank.rglob('*'):
        if f.is_file():
            destination = project / 'memory/distilled_v1' / f.relative_to(frozen_bank)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(f.read_bytes())
    profile = read(model_profile or project / 'models/lanxiong_deepseek_out24576.json')
    def no_credentials(value):
        if isinstance(value,dict):
            for key,item in value.items():
                normalized=key.lower().replace('-','_')
                if normalized in {'api_key','authorization','access_token','password','secret','token'} or normalized.endswith(('_api_key','_access_token')):
                    raise ValueError('Profile must reference an environment variable, not store credentials')
                no_credentials(item)
        elif isinstance(value,list):
            for item in value: no_credentials(item)
    no_credentials(profile)
    if not model_profile:
        profile['configuration_note'] = (
        'Formal restore starting profile. Actual remote output/context capability remains unverified. '
        '24576 is the inherited output ceiling, not a claimed provider maximum. '
        'Change only after a separate development check; freeze the SAME profile on all PCs before formal runs.')
    write(project / 'models/formal_profile_v01.json', profile)
    for short in ['spooky', 'leaf', 'insults', 'nomad']:
        config = read(project / 'tasks' / short / 'task.json')
        config['prompt'] = 'prompt_formal_v01.txt'
        config['executor_version'] = 'fivepc-v01'
        config_path = project / 'tasks' / short / 'task_formal_v01.json'
        write(config_path, config)
        trial = (config_path.parent / config['trial']).resolve()
        (config_path.parent / config['prompt']).write_text(make_prompt(config, trial), encoding='utf-8')
    if archive:
        from cactus_adapter import prepare
        trial = project / 'runs/formal-data/aerial-cactus-identification'
        private = project.parent / 'a11-evaluation-formal-v01/aerial-cactus-identification'
        prepare(archive, trial, private)
        config = {
            'id': 'aerial-cactus-identification', 'trial': '../../runs/formal-data/aerial-cactus-identification',
            'prompt': 'prompt_formal_v01.txt', 'input_files': ['train.csv', 'dev.csv', 'test.csv', 'sample_submission.csv', 'images.zip'],
            'protected_trial_files': ['evaluator/dev_labels.csv', 'manifest.json'],
            'outputs': [{'file': n, 'ids_from': src, 'id_column': 'id', 'columns': ['id', 'has_cactus']}
                        for n, src in [('dev_predictions.csv', 'dev.csv'), ('submission.csv', 'sample_submission.csv')]],
            'metric': {'key': 'dev_auc', 'name': 'ROC AUC', 'lower_is_better': False},
            'evaluator': {'callable': 'tasks.cactus.evaluator:score',
                          'source_files': ['evaluator.py', '../../fivepc/cactus_adapter.py']},
            'feedback_instruction': '\n修复错误或改善开发 AUC，仍只返回一份完整 Python 脚本。\n',
            'memory_tags': ['image', 'classification', 'auc', 'gpu']}
        write(project / 'tasks/cactus/task_formal_v01.json', config)
        (project / 'tasks/cactus/__init__.py').write_text('', encoding='utf-8')
        (project / 'tasks/cactus/evaluator.py').write_text('from fivepc.cactus_adapter import score\n', encoding='utf-8')
        (project / 'tasks/cactus/prompt_formal_v01.txt').write_text(make_prompt(config, trial), encoding='utf-8')
    generated = [target, project / 'process_control.py', project / 'agent_checkpoint.py', project / 'cross_memory.py',
                 *project.glob('memory/distilled_v1/**/*.json'), project / 'models/formal_profile_v01.json',
                 *project.glob('tasks/*/task_formal_v01.json'), *project.glob('tasks/*/prompt_formal_v01.txt'),
                 *project.glob('fivepc/*.py')]
    receipt_value = {'version': 'fivepc-memory-v07', 'backup': str(backup), 'project': str(project),
                     'source_agent_sha256': source_agent_hash, 'paid_requests_during_install': 0,
                     'generated_sha256': {str(f.relative_to(project)): sha(f) for f in generated},
                     'cactus_prepared': bool(archive), 'archive_edited': False}
    write(project / 'fivepc_install.json', receipt_value)
    return receipt_value


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--backup', type=Path, required=True)
    p.add_argument('--project', type=Path, required=True)
    p.add_argument('--cactus-zip', type=Path)
    p.add_argument('--model-profile', type=Path)
    a = p.parse_args()
    print(json.dumps(install(a.backup, a.project, Path(__file__).parent, a.cactus_zip, a.model_profile), ensure_ascii=False))
