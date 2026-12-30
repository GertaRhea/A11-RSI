"""Trusted static registry scorer; aggregate output only."""
import json,sys
from ..core import read
from .adapters.table import score_rows, read_csv
if __name__=="__main__":
    path,truth,classes,*task=sys.argv[1:]; classes=json.loads(classes)
    if not task or task[0]=="spooky-author-identification":
        from ..data import score,read_predictions
        value=score(read_predictions(path,classes),read(truth),"author",classes)
    else:value=score_rows(task[0],read(truth),read_csv(path)[1],classes)
    print(json.dumps({"score":value},allow_nan=False))
