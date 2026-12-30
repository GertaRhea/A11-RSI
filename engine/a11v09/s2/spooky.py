"""Trusted Spooky split, views and strict CSV validation."""
import csv, io, math
from pathlib import Path
from ..core import IntegrityError, atomic, digest, sha
from ..data import fixture, manifest, score, read_predictions, write_predictions
from ..real_data import prepare_fixed, read_table
from .config import TASK,is_offline

def write_rows(path,rows,fields):
    buf=io.StringIO(newline="")
    w=csv.DictWriter(buf,fieldnames=fields); w.writeheader()
    w.writerows([{k:r[k] for k in fields} for r in rows])
    atomic(path,buf.getvalue().encode())

class SpookyAdapter:
    def __init__(self,spec,paths):
        self.spec=spec; self.paths=paths; self.labels=["author"]
        if is_offline(spec):
            d=fixture(TASK,spec["seed"])
            self.classes=d["classes"]
            self.train={".3":d["subsets"]["0.3"],"1.0":d["subsets"]["1.0"]}
            self.dev=d["dev"]; self.policy=d["policy"]; self.test=d["hidden"]
            self.card=manifest(d)
        else:
            root=Path(paths["week1"]); public=Path(paths["public"])
            card,subsets,dev,truth=prepare_fixed(root,TASK,spec["seed"])
            self.classes=card["classes"]
            self.train={".3":subsets["0.3"],"1.0":subsets["1.0"]}
            labels={r["id"]:r["author"] for r in truth}
            self.dev=[dict(r,author=labels[r["id"]]) for r in dev]
            ids=set(card["partitions"]["policy"]["ids"])
            self.policy=[r for r in read_table(root/"agent_task/train.csv",("id","text","author")) if r["id"] in ids]
            self.test=read_table(public/"test.csv",("id","text"))
            sample=read_table(public/"sample_submission.csv",("id",*self.classes))
            with (public/"sample_submission.csv").open(encoding="utf-8-sig",newline="") as f:
                if next(csv.reader(f))!=["id",*self.classes]: raise IntegrityError("sample column order")
            test_by_id={r["id"]:r for r in self.test}
            if set(test_by_id)!={r["id"] for r in sample}: raise IntegrityError("public sample mismatch")
            self.test=[test_by_id[r["id"]] for r in sample]
            hist=root/"agent_task/test.csv"
            if hist.exists():
                old={r["id"]:r["text"] for r in read_table(hist,("id","text"))}
                if old!={r["id"]:r["text"] for r in self.test}: raise IntegrityError("historical/public test conflict")
            card["public_sha256"]={p:sha(public/p) for p in ("test.csv","sample_submission.csv")}
            self.card=card
        self.verify()

    def task_contract(self):
        return "Spooky three-class log loss (lower better). Train id,text,author; predict id,text. Output id,"+",".join(self.classes)+" probabilities summing to one."

    def inspect(self): return self.card
    prepare=inspect
    def verify(self):
        parts=[{r["id"] for r in x} for x in (self.train["1.0"],self.dev,self.policy,self.test)]
        if sum(map(len,parts))!=len(set.union(*parts)): raise IntegrityError("split overlap")
        if not {r["id"] for r in self.train[".3"]} <= parts[0]: raise IntegrityError("non-nested subsets")
        if not all(parts): raise IntegrityError("empty partition")
        return digest(self.card)
    def rows(self,tier,role):
        if tier not in ("L1","L2") or role not in ("search","policy","test_export"): raise IntegrityError("invalid view")
        if tier=="L1" and role=="test_export": raise IntegrityError("L1 has no official prediction")
        return self.train[".3" if tier=="L1" else "1.0"], {"search":self.dev,"policy":self.policy,"test_export":self.test}[role]

    def materialize(self,directory,tier,role):
        train,target=self.rows(tier,role)
        directory.mkdir()
        write_rows(directory/"train.csv",train,["id","text","author"])
        write_rows(directory/"dev.csv",self.dev,["id","text"])
        write_rows(directory/"test.csv",target,["id","text"])
        write_rows(directory/"sample_submission.csv",[dict(id=r["id"],**{c:1/len(self.classes) for c in self.classes}) for r in target],["id",*self.classes])
        return {"train_rows":len(train),"target_rows":len(target),"role":role}

    def read_outputs(self,path,truth,ordered=False):
        with Path(path).open(encoding="utf-8",newline="") as f:
            if next(csv.reader(f),[])!=["id",*self.classes]: raise IntegrityError("prediction column order")
        pred=read_predictions(path,self.classes)
        # Strict validation independent of availability of true labels.
        ids=[r["id"] for r in truth]; actual=[r["id"] for r in pred]
        if len(actual)!=len(ids) or set(actual)!=set(ids) or len(actual)!=len(set(actual)) or ordered and actual!=ids: raise IntegrityError("prediction IDs")
        for row in pred:
            ps=[row[c] for c in self.classes]
            if not all(math.isfinite(p) and 0<=p<=1 for p in ps) or abs(sum(ps)-1)>1e-6: raise IntegrityError("invalid probabilities")
        return pred

    def score_dev(self,path):
        return score(self.read_outputs(path,self.dev,ordered=True),self.dev,"author",self.classes)

    def validate_submission(self,path,role):
        target={"search":self.dev,"policy":self.policy,"test_export":self.test}[role]
        return self.read_outputs(path,target,ordered=True)
