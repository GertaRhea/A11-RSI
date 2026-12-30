import json
from typing import TypedDict, Optional
from ..core import ConfigError, IntegrityError, AdmissionError, digest

class RepairableChangeError(AdmissionError):
    """Only received model content or generated change admission failures."""

canonical_hash = digest

class ModelSpec(TypedDict):
    profile: str
    model: str

class CampaignSpec(TypedDict):
    schema_version: str
    preset: str
    task_id: str

class BudgetView(TypedDict):
    total: int
    meta: int
    task: int

class EvalReceipt(TypedDict):
    evaluation_id: str
    version_id: str
    tier: str
    status: str

class Stage1Projection(TypedDict, total=False):
    stage1: dict

class PublicState(Stage1Projection):
    state_hash: str
    campaign_id: str
    allowed_actions: list

class Plan(TypedDict):
    decision_id: str
    state_hash: str
    action: str

class ChangeSet(TypedDict):
    decision_id: str
    parent_id: str
    parent_hash: str
    writes: list

class EvolutionRecord(TypedDict):
    decision_id: str
    version_id: str

def parse_strict(raw):
    def pairs(items):
        values = {}
        for key, value in items:
            if key in values:
                raise ConfigError("duplicate JSON key: " + key)
            values[key] = value
        return values
    def bad(value):
        raise ConfigError("non-finite JSON: " + value)
    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=bad)
        digest(value)
        return value
    except (ValueError, TypeError) as e:
        raise ConfigError(str(e)) from e

def exact(obj, required, optional=()):
    if not isinstance(obj,dict) or set(required)-set(obj) or set(obj)-set(required)-set(optional):
        raise ConfigError("invalid or unknown fields")
    return obj

def validate_refs(refs, allowed):
    if not isinstance(refs,list) or any(not isinstance(x,str) or x not in allowed for x in refs) or len(refs)!=len(set(refs)):
        raise IntegrityError("invalid references")
    return refs
