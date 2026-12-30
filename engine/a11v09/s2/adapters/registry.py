"""Static task registry. No user-supplied scorer paths are loaded."""
from dataclasses import dataclass
from ...core import ConfigError
@dataclass(frozen=True)
class TaskSpec:
    alias: str
    task_id: str
    metric: str
    targets: tuple
    label: str = ''
    @property
    def higher_is_better(self): return self.metric == 'auc'
    @property
    def description(self):
        return f'{self.task_id}; {"maximize" if self.higher_is_better else "minimize"} {self.metric}; target(s): {", ".join(self.targets or (self.label,))}'
SPECS=(TaskSpec('spooky','spooky-author-identification','logloss',('EAP','HPL','MWS'),'author'),TaskSpec('leaf','leaf-classification','logloss',(),'species'),TaskSpec('jigsaw','jigsaw-toxic-comment-classification-challenge','auc',('toxic','severe_toxic','obscene','threat','insult','identity_hate')),TaskSpec('may','tabular-playground-series-may-2022','auc',('target',)),TaskSpec('nomad','nomad2018-predict-transparent-conductors','rmsle',('formation_energy_ev_natom','bandgap_energy_ev')))
REGISTRY={k:s for s in SPECS for k in (s.alias,s.task_id)}
def get_spec(task):
    try:return REGISTRY[task]
    except (KeyError,TypeError):raise ConfigError('unsupported task: '+str(task)) from None

def build_adapter(spec,paths):
    if get_spec(spec['task_id']).alias=='spooky':
        from ..spooky import SpookyAdapter
        a=SpookyAdapter(spec,paths)
    else:
        from .table import TableAdapter
        a=TableAdapter(spec,paths)
    from ..config import is_offline
    if not is_offline(spec):
        from pathlib import Path
        from ...core import read,digest,IntegrityError
        card=Path(paths["week1"])/"split_card.json"
        if card.is_file() and digest(read(card))!=a.verify():raise IntegrityError("frozen split card mismatch")
    return a
