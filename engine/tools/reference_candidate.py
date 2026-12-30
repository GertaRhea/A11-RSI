"""Small trusted non-model reference per task; no official test is mounted."""
import csv,argparse,collections,math
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument('--data-dir',type=Path,required=True);p.add_argument('--output-dir',type=Path,required=True);a=p.parse_args();d=a.data_dir
 with (d/'sample_submission.csv').open(newline='',encoding='utf-8-sig') as f:cols=next(csv.reader(f))
 with (d/'train.csv').open(newline='',encoding='utf-8-sig') as f:train=list(csv.DictReader(f))
 label=next((x for x in ('author','species') if x in train[0]),None)
 if label:
  counts=collections.Counter(r[label] for r in train);pred={k:(counts[k]+1)/(len(train)+len(cols)-1) for k in cols[1:]}
 else:pred={k:sum(float(r[k]) for r in train)/len(train) for k in cols[1:]}
 for src,out in [('dev.csv','dev_predictions.csv'),('test.csv','submission.csv')]:
  with (d/src).open(newline='',encoding='utf-8-sig') as f,(a.output_dir/out).open('w',newline='',encoding='utf-8') as g:
   w=csv.DictWriter(g,fieldnames=cols);w.writeheader();w.writerows(dict(id=r['id'],**pred) for r in csv.DictReader(f))
if __name__=='__main__':main()
