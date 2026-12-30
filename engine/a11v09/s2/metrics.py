import math
from .adapters.registry import get_spec
from ..core import IntegrityError
def utility(raw,task='spooky',metric=None):
    if not isinstance(raw,(int,float)) or isinstance(raw,bool) or not math.isfinite(raw):raise IntegrityError('nonfinite score')
    return raw if (metric=='auc' if metric else get_spec(task).higher_is_better) else -raw
def gain(new,old,task='spooky'):return utility(new,task)-utility(old,task)
def row_utility(row,key='policy_score'):return utility(row[key],row.get('task','spooky'))
