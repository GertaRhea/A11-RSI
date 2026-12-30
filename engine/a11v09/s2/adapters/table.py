"""Trusted generic table adapter using frozen historical Dev identities."""
import csv,math,collections
from pathlib import Path
from ...core import IntegrityError,digest,sha,read
from ...real_data import LEAF_FEATURES
from ..spooky import write_rows
from ..config import is_offline
from ..model_gateway import legacy_path
from .registry import get_spec

def read_csv(path):
    legacy_path()
    from a11v08.tasks import read_csv as load,by_id
    fields,rows=load(Path(path)); by_id(rows,'id'); return list(fields),rows

def score_rows(task,truth,pred,classes):
    spec=get_spec(task); legacy_path()
    from a11v08.tasks import TASKS,score,by_id
    if spec.label:
        actual=by_id(truth,'id'); predicted=by_id(pred,'id')
        if actual.keys()!=predicted.keys(): raise IntegrityError('prediction IDs')
        eps=math.ulp(1.)
        return -sum(math.log(max(eps,min(1-eps,float(predicted[k][r[spec.label]])))) for k,r in actual.items())/len(actual)
    return score(TASKS[spec.task_id],truth,pred)

def stable(rows,seed,task): return sorted(rows,key=lambda r:(digest([seed,task,r['id']]),r['id']))

def partition(spec,rows,seed):
    # Keep historical Dev; create new deterministic Policy and nested 30% pool.
    if spec.label:
        groups=collections.defaultdict(list)
        for r in rows: groups[r[spec.label]].append(r)
        policy=[]; rest=[]; groups2=[]
        for k,rs in sorted(groups.items()):
            rs=stable(rs,seed,spec.task_id); n=1 if spec.alias=='leaf' else math.ceil(.15*len(rs))
            if len(rs)-n<1:raise IntegrityError('class coverage impossible')
            policy+=rs[:n]; rest+=rs[n:];groups2.append(rs[n:])
        counts=[min(len(g),max(2,math.floor(.3*len(g)))) for g in groups2]
        target=round(.3*len(rest)); order=sorted(range(len(groups2)),key=lambda i:(-(.3*len(groups2[i])%1),i))
        for i in order:
            if sum(counts)>=target:break
            if counts[i]<len(groups2[i]):counts[i]+=1
        small=[r for g,n in zip(groups2,counts) for r in g[:n]]
        return policy,rest,small
    if spec.metric=='auc':
        legacy_path(); from a11v08.lite import split; from a11v08.tasks import TASKS
        rest,policy,_=split(TASKS[spec.task_id],rows,.15)
        _,small,_=split(TASKS[spec.task_id],rest,.30)
        return policy,rest,small
    rs=stable(rows,seed,spec.task_id); n=max(1,round(.15*len(rs))); rest=rs[n:]; return rs[:n],rest,rest[:max(1,round(.30*len(rest)))]

class TableAdapter:
    def __init__(self,spec,paths):
        self.spec=spec; self.task=get_spec(spec['task_id']); self.paths=paths
        if is_offline(spec):
            self.classes=list(self.task.targets or tuple(f'class{i:02}' for i in range(99)))
            self.features=['id',*(LEAF_FEATURES if self.task.alias=='leaf' else ('comment_text',) if self.task.alias=='jigsaw' else ('x',))]
            labels=[self.task.label] if self.task.label else self.classes
            def rows(role,n,truth=True):
                out=[]
                for i in range(n):
                    row={f:str(i%7) for f in self.features};row['id']=f'{role}-{i}'
                    if truth:
                        if self.task.label:row[self.task.label]=self.classes[i%len(self.classes)]
                        elif self.task.metric=='auc':row.update({k:str((i+j)%2) for j,k in enumerate(labels)})
                        else:row.update({k:str((i+j)%5/3) for j,k in enumerate(labels)})
                    out.append(row)
                return out
            n=99 if self.task.label else 12
            self.dev=rows('dev',n);self.policy=rows('policy',n);self.test=rows('test',n,False)
            self.train={'.3':rows('train',n*2),'1.0':rows('train',n*6)}; hashes={}; source='fixture'
        else:
            root=Path(paths['week1']); public=Path(paths.get('public',root/'agent_task'))
            train_cols,train=read_csv(root/'agent_task/train.csv'); self.features,dev=read_csv(root/'agent_task/dev.csv'); _,truth=read_csv(root/'evaluator/dev_labels.csv')
            test_cols,test=read_csv(public/'test.csv'); sample_cols,samples=read_csv(public/'sample_submission.csv');self.classes=sample_cols[1:]
            labels=[self.task.label] if self.task.label else list(self.task.targets)
            if sample_cols[0]!='id' or (self.task.label and len(self.classes)!=99) or (not self.task.label and self.classes!=list(self.task.targets)):raise IntegrityError('sample columns')
            if set(train_cols)!=set(self.features)|set(labels) or set(test_cols)!=set(self.features):raise IntegrityError('feature contract')
            if self.task.alias=='leaf' and set(self.features)!= {'id',*LEAF_FEATURES}:raise IntegrityError('leaf features')
            lookup={r['id']:r for r in truth}; test_lookup={r['id']:r for r in test}
            if set(lookup)!={r['id'] for r in dev} or set(test_lookup)!={r['id'] for r in samples}:raise IntegrityError('ID mismatch')
            if any(set(r)!=set(['id',*labels]) for r in truth):raise IntegrityError('truth columns')
            self.dev=[dict(r,**{k:lookup[r['id']][k] for k in labels}) for r in dev]; self.test=[test_lookup[r['id']] for r in samples]
            if self.task.metric=='auc' and any(r[k] not in ('0','1') for r in train+self.dev for k in labels):raise IntegrityError('invalid binary label')
            if self.task.metric=='rmsle' and any(not math.isfinite(float(r[k])) or float(r[k])<0 for r in train+self.dev for k in labels):raise IntegrityError('invalid regression target')
            self.policy,large,small=partition(self.task,train,spec['seed']); self.train={'.3':small,'1.0':large}
            inputs={'train':root/'agent_task/train.csv','dev':root/'agent_task/dev.csv','truth':root/'evaluator/dev_labels.csv','test':public/'test.csv','sample':public/'sample_submission.csv'}
            hashes={k:sha(p) for k,p in inputs.items()}; source='historical-fixed-dev-v1'
            if (root/'inputs.manifest.json').is_file():
                m=read(root/'inputs.manifest.json');
                for k,h in m['hashes'].items():
                    if sha(root/k)!=h:raise IntegrityError('input manifest mismatch: '+k)
        self.labels=[self.task.label] if self.task.label else self.classes
        parts={'L1':self.train['.3'],'L2':self.train['1.0'],'dev':self.dev,'policy':self.policy,'test':self.test}
        self.card={'task':self.task.task_id,'algorithm':source,'seed':spec['seed'],'features':self.features,'classes':self.classes,'hashes':hashes,'metric':self.task.metric,'partitions':{k:{'count':len(v),'id_hash':digest([r['id'] for r in v])} for k,v in parts.items()},'actual_l1_ratio':len(parts['L1'])/len(parts['L2'])}
        self.verify()
    def verify(self):
        parts=[{r['id'] for r in x} for x in (self.train['1.0'],self.dev,self.policy,self.test)]
        if sum(map(len,parts))!=len(set.union(*parts)) or not all(parts) or not {r['id'] for r in self.train['.3']}<=parts[0]:raise IntegrityError('invalid split')
        for rows in (*self.train.values(),self.dev,self.policy):
            if self.task.label and {r[self.task.label] for r in rows}!=set(self.classes):raise IntegrityError('class coverage')
            if self.task.metric=='auc' and any({r[k] for r in rows}!={'0','1'} for k in self.classes):raise IntegrityError('AUC coverage')
        return digest(self.card)
    def inspect(self):return self.card
    prepare=inspect
    def rows(self,tier,role):
        if tier not in ('L1','L2') or role not in ('search','policy','test_export') or tier=='L1' and role=='test_export':raise IntegrityError('view contract')
        return self.train['.3' if tier=='L1' else '1.0'],{'search':self.dev,'policy':self.policy,'test_export':self.test}[role]
    def materialize(self,directory,tier,role):
        train,target=self.rows(tier,role);directory.mkdir();write_rows(directory/'train.csv',train,[*self.features,*self.labels]);write_rows(directory/'dev.csv',self.dev,self.features);write_rows(directory/'test.csv',target,self.features)
        write_rows(directory/'sample_submission.csv',[dict(id=r['id'],**{k:1/len(self.classes) if self.task.label else 0.5 for k in self.classes}) for r in target],['id',*self.classes]);return {'train_rows':len(train),'target_rows':len(target),'role':role}
    def read_outputs(self,path,truth,ordered=False):
        fields,pred=read_csv(path); ids=[r['id'] for r in truth]; actual=[r['id'] for r in pred]
        if fields!=['id',*self.classes] or set(ids)!=set(actual) or len(ids)!=len(actual) or ordered and ids!=actual:raise IntegrityError('prediction shape/IDs/order')
        for row in pred:
            vals=[float(row[k]) for k in self.classes]
            if any(not math.isfinite(x) or x<0 or self.task.metric!='rmsle' and x>1 for x in vals) or self.task.label and abs(sum(vals)-1)>1e-6:raise IntegrityError('prediction values')
        return pred
    def score_dev(self,path):return score_rows(self.task.task_id,self.dev,self.read_outputs(path,self.dev,ordered=True),self.classes)
    def validate_submission(self,path,role):return self.read_outputs(path,{'search':self.dev,'policy':self.policy,'test_export':self.test}[role],ordered=True)
    def task_contract(self):
        return f'{self.task.description}. Train only on train.csv ({", ".join(self.features+self.labels)}); predict dev.csv and test.csv ({", ".join(self.features)}). Output columns id,{",".join(self.classes)} in corresponding input order. '+('Probabilities sum to one.' if self.task.label else 'Independent probabilities between zero and one.' if self.task.metric=='auc' else 'Finite nonnegative regression values.')
    def fixture_predictions(self,path,rows,n):
        # Synthetic only; never executed against public data.
        pred=[]
        for i,r in enumerate(rows):
            if self.task.label:
                p={k:1/len(self.classes) for k in self.classes}
            elif self.task.metric=='auc':p={k:((i+j)%2)*.8+.1 if n in (3,4) else .5 for j,k in enumerate(self.classes)}
            else:p={k:float((i+j)%5/3) if n in (3,4) else .5 for j,k in enumerate(self.classes)}
            pred.append(dict(id=r['id'],**p))
        write_rows(path,pred,['id',*self.classes])
