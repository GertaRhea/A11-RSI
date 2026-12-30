import math, csv
from collections import Counter
from pathlib import Path
from .core import *

TASKS={'spooky-author-identification':('author',['EAP','HPL','MWS'],[.1,.3,1.]),
       'leaf-classification':('species',[f'species_{i:02d}' for i in range(99)],[.5,1.])}
def fixture(task,seed=42):
    label,classes,levels=TASKS[task]
    train=[]; dev=[]; policy=[]; hidden=[]
    # Distinct deterministic rows and labels. No real competition data.
    for i,c in enumerate(classes):
        n=30 if label=='author' else 8
        for j in range(n+6):
            row_id = f"r{i:03d}_{j:03d}"
            # Integer-derived, exactly representable features are portable across libm implementations.
            noise = [int(digest([seed, row_id, dimension])[:3], 16) - 2048 for dimension in range(2)]
            row = {"id": row_id, label: c,
                   "features": [i + noise[0] / 4096, i % 3 + noise[1] / 4096]}
            if label=='author':
                row['text']=f'word{i} common '+('word'+str((i+1)%len(classes)) if j%5==0 else f'word{i}')
            (train if j<n else dev if j<n+2 else policy if j<n+4 else hidden).append(row)
    ordered={}
    for c in classes:
        rows=sorted((r for r in train if r[label]==c),key=lambda r:(digest([seed, r['id']]), r['id']))
        ordered[c]=rows
    subsets={str(r):[x for c in classes for x in ordered[c][:max(1,math.ceil(len(ordered[c])*r))]] for r in levels}
    return dict(task=task,seed=seed,label=label,classes=classes,levels=levels,train=train,dev=dev,policy=policy,hidden=hidden,subsets=subsets)

def manifest(data):
    parts={k:sorted(r['id'] for r in data[k]) for k in ('train','dev','policy','hidden')}
    if sum(map(len,parts.values()))!=len(set().union(*(set(x) for x in parts.values()))): raise IntegrityError('Split overlap')
    subsets={k:sorted(r['id'] for r in v) for k,v in data['subsets'].items()}
    previous=set()
    for k,ids in sorted(subsets.items(),key=lambda x:float(x[0])):
        if not previous<=set(ids)<=set(parts['train']): raise IntegrityError('Subset nesting')
        previous=set(ids)
    return dict(task=data['task'],seed=data['seed'],label=data['label'],classes=data['classes'],
                partitions=parts,subset_ids=subsets,subset_counts={k:dict(Counter(r[data['label']] for r in rows)) for k,rows in data['subsets'].items()},
                data_hash=digest(data),algorithm='fixture-stratified-prefix-v2')

def public(rows,label): return [{k:v for k,v in r.items() if k!=label} for r in rows]
def view(data,ratio,role):
    if role not in ('dev','policy','hidden'): raise ConfigError('Invalid target role')
    return {'train':data['subsets'][str(float(ratio))], 'test':public(data[role],data['label']),
            'classes':data['classes'],'label':data['label'],'role':role}

def train_model(train,label,classes,variant):
    # Trusted small real model: centroid / text-token multinomial NB, JSON parameters.
    if variant not in ('centroid','wide','text_nb'): raise ConfigError('Unknown fixture algorithm')
    groups={c:[r for r in train if r[label]==c] for c in classes}
    if any(not rows for rows in groups.values()): raise IntegrityError('Training class missing')
    if variant=='text_nb' and 'text' in train[0]:
        vocab=sorted({w for r in train for w in r['text'].split()})
        counts={c:dict(Counter(w for r in rows for w in r['text'].split())) for c,rows in groups.items()}
        return {'kind':'nb','classes':classes,'counts':counts,'vocab':vocab}
    return {'kind':'centroid','classes':classes,'scale':1.0 if variant=='centroid' else 3.0,
            'means':{c:[sum(r['features'][i] for r in rows)/len(rows) for i in range(len(rows[0]['features']))] for c,rows in groups.items()}}

def predict(model,rows):
    out=[]
    for row in rows:
        scores=[]
        for c in model['classes']:
            if model['kind']=='nb':
                counts=model['counts'][c]; total=sum(counts.values())+len(model['vocab'])
                scores.append(sum(math.log((counts.get(w,0)+1)/total) for w in row['text'].split()))
            else: scores.append(-sum((a-b)**2 for a,b in zip(row['features'],model['means'][c]))/model['scale'])
        m=max(scores); ps=[math.exp(s-m) for s in scores]; z=sum(ps)
        out.append(dict(id=row['id'],**{c:p/z for c,p in zip(model['classes'],ps)}))
    return out

def score(preds,truth,label,classes):
    expected={r['id']:r[label] for r in truth}
    if not expected or set(expected.values()) - set(classes): raise IntegrityError('Invalid truth labels')
    if len(expected)!=len(truth) or len(preds)!=len(expected) or len({r['id'] for r in preds})!=len(preds):
        raise IntegrityError('Duplicate or missing row')
    terms=[]
    for r in preds:
        if r['id'] not in expected or set(r)!={'id',*classes}: raise IntegrityError('ID/class mismatch')
        ps=[r[c] for c in classes]
        if any(type(p) not in (int,float) or not math.isfinite(p) or p<0 or p>1 for p in ps) or abs(sum(ps)-1)>1e-6:
            raise IntegrityError('Illegal probability')
        terms.append(-math.log(max(1e-15,min(1-1e-15,r[expected[r['id']]]))))
    return math.fsum(terms)/len(terms)

def write_predictions(path,rows,classes):
    import io
    f=io.StringIO(newline=''); writer=csv.DictWriter(f,fieldnames=['id',*classes]); writer.writeheader(); writer.writerows(rows)
    atomic(path,f.getvalue().encode())

def read_predictions(path,classes):
    with Path(path).open(encoding='utf-8',newline='') as f:
        reader=csv.DictReader(f)
        if not reader.fieldnames or len(reader.fieldnames)!=len(set(reader.fieldnames)) or set(reader.fieldnames)!={'id',*classes}: raise IntegrityError('Invalid probability columns')
        rows = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise IntegrityError('Invalid probability row length')
            try:
                rows.append(dict(id=row['id'], **{c: float(row[c]) for c in classes}))
            except ValueError as error:
                raise IntegrityError('Invalid probability value') from error
        return rows
