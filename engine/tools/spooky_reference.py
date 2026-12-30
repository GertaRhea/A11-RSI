"""Developer-authored fixed solve.py for non-model validation only."""
import argparse,csv
from pathlib import Path
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.naive_bayes import MultinomialNB

def rows(p):
    with p.open(encoding="utf-8-sig",newline="") as f:return list(csv.DictReader(f))
def main():
    p=argparse.ArgumentParser(); p.add_argument("--data-dir",type=Path,required=True); p.add_argument("--output-dir",type=Path,required=True); a=p.parse_args()
    train=rows(a.data_dir/"train.csv"); sample=rows(a.data_dir/"sample_submission.csv")
    classes=[k for k in sample[0] if k!="id"]
    vector=TfidfVectorizer(ngram_range=(1,2),min_df=2,max_features=50000)
    X=vector.fit_transform([r["text"] for r in train]); model=MultinomialNB(alpha=.1).fit(X,[r["author"] for r in train])
    a.output_dir.mkdir(exist_ok=True)
    for inp,out in (("dev.csv","dev_predictions.csv"),("test.csv","submission.csv")):
        data=rows(a.data_dir/inp); pred=model.predict_proba(vector.transform([r["text"] for r in data]))
        with (a.output_dir/out).open("w",encoding="utf-8",newline="") as f:
            w=csv.writer(f); w.writerow(["id",*classes])
            for r,ps in zip(data,pred): w.writerow([r["id"],*[ps[list(model.classes_).index(c)] for c in classes]])
if __name__=="__main__": main()
