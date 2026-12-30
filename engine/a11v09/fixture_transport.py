"""Deterministic, closed offline response fixtures for controller recovery tests."""

from .core import ConfigError

VARIANTS = ("centroid", "wide", "text_nb", "truncated")
HTTP_FAILURES = (401, 403, 429)
FAILURE_STATES = ("truncated", "unknown_request", *(f"http_{code}" for code in HTTP_FAILURES))


def validate_responses(responses, maximum):
    if responses is None:
        return None
    if not isinstance(responses, list) or not 1 <= len(responses) <= maximum:
        raise ConfigError("Offline response script must fit the evaluation request budget")
    scripted = []
    for item in responses:
        if not isinstance(item, dict):
            raise ConfigError("Invalid offline response")
        if (set(item) in ({"variant"}, {"variant", "export_weight"}) and item["variant"] in VARIANTS and
                ("export_weight" not in item or (item["variant"] != "truncated" and
                                                  type(item["export_weight"]) is bool))):
            scripted.append(dict(item))
        elif (set(item) == {"http_status"} and type(item["http_status"]) is int
              and item["http_status"] in (401, 403)):
            scripted.append(dict(item))
        elif (set(item) == {"http_status", "retry_after"} and type(item["http_status"]) is int
              and item["http_status"] == 429 and type(item["retry_after"]) is int
              and 1 <= item["retry_after"] <= 3600):
            scripted.append(dict(item))
        else:
            raise ConfigError("Invalid offline response")
    return scripted


def default_variant(attempt, strategy, task, mode):
    if attempt == 1 and strategy == "greedy" and mode != "refine":
        return "truncated"
    if attempt == 2 and task.startswith("spooky"):
        return "text_nb"
    return "centroid" if attempt % 2 else "wide"
