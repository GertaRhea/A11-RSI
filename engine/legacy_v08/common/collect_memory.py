"""Collect matched memory on/off groups, optionally grade frozen finals. Zero API calls."""
import argparse
import csv
import json
from pathlib import Path
from io_utils import read, write, sha
from report import grade


def collect(roots, output, backup=None, private_root=None):
    rows, seen, identities = [], {}, {}
    for root in roots:
        for path in sorted(Path(root).rglob('group_result.json')):
            group = read(path)
            rid = group['run_id']
            if rid in identities:
                if identities[rid] != sha(path):
                    raise ValueError('Conflicting duplicate run: '+rid)
                continue
            identities[rid] = sha(path)
            protocol = group['protocol']
            enabled = protocol['memory']
            cell = (group['task'],group['repeat'],enabled)
            if cell in seen:
                raise ValueError('Multiple identities for one paired cell')
            normalized = {k:v for k,v in protocol.items() if not k.startswith('memory')}
            identity = (normalized,group['model_profile_sha256'],group['agent_source_sha256'])
            other = seen.get((cell[0],cell[1],not enabled))
            if other is not None and other != identity:
                raise ValueError('Unmatched budget/profile/source in paired arms')
            seen[cell] = identity
            official = {'status':'pending'}
            if backup is not None and private_root is not None:
                try:
                    official = grade(path.parent, backup, private_root)
                except Exception as error:
                    official = {'status':'grading_blocked','error':str(error)}
            rows.append({'task':cell[0],'repeat':cell[1],'memory_enabled':enabled,
                'run_id':rid,'source_run_dir':str(path.parent),
                'final_valid_dev':group.get('final_valid_dev'),'dev_metric':group.get('dev_metric'),
                'metric':group.get('metric'),'generation_requests':group.get('generation_requests'),
                'input_tokens_observed':group.get('input_tokens_observed'),
                'output_tokens_observed':group.get('output_tokens_observed'),
                'reasoning_tokens_observed':group.get('reasoning_tokens_observed'),
                'gpu_allocated_hours':group.get('gpu_allocated_hours'),
                'timing_complete':group.get('timing_complete'),'usage_complete':group.get('usage_complete'),
                'actual_api_cost':group.get('actual_api_cost'),
                'official_status':official['status'],'hidden_score':official.get('score'),
                'any_medal':official.get('any_medal'),'historical_beat_ratio':official.get('historical_beat_ratio'),
                'dev_to_hidden_gap':official.get('dev_to_hidden_gap'),
                'official_details':official,'protocol':protocol})
    rows.sort(key=lambda r:(r['task'],r['repeat'],r['memory_enabled']))
    out=Path(output);out.mkdir(parents=True,exist_ok=False)
    write(out/'memory_results.json',{'rows':rows,'paid_requests':0,'scope':'paired heldout tasks; no averaging different task metrics',
        'incomplete_pairs':[list(k) for k in seen if (k[0],k[1],not k[2]) not in seen],
        'deduplicated_group_hashes':identities,'memory_build_cost':'See bundled memory_build_evidence/request_ledger.json; separate from run costs'})
    if rows:
        with (out/'memory_results.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader()
            for row in rows:
                writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()})
    return {'received_groups':len(rows),'incomplete_pairs':sum((k[0],k[1],not k[2]) not in seen for k in seen),'output':str(out)}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--roots',type=Path,nargs='+',required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--backup',type=Path)
    p.add_argument('--private-root',type=Path)
    a=p.parse_args()
    print(json.dumps(collect(a.roots,a.output,a.backup,a.private_root),ensure_ascii=False))
