"""Load task-specific data, output contracts, metrics and evaluator entry points."""

import csv
import importlib
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TaskConfig:
    path: Path
    settings: dict

    @classmethod
    def load(cls, path):
        path = Path(path).expanduser().resolve()
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
        for key in ("id", "trial", "prompt", "input_files", "outputs", "metric",
                    "evaluator", "protected_trial_files", "feedback_instruction"):
            if key not in settings:
                raise ValueError(f"{path}: missing task field {key!r}")
        metric = settings["metric"]
        if not isinstance(metric["lower_is_better"], bool):
            raise ValueError("metric.lower_is_better must be a boolean")
        if not settings["input_files"] or len(set(settings["input_files"])) != len(settings["input_files"]):
            raise ValueError("input_files must contain unique file names")
        for name in settings["input_files"]:
            if Path(name).name != name or name in (".", ".."):
                raise ValueError(f"Input must be a file name: {name!r}")
        for output in settings["outputs"]:
            if output["ids_from"] not in settings["input_files"]:
                raise ValueError(f"Output ID source is not an input: {output['ids_from']}")
            if output["id_column"] not in output["columns"]:
                raise ValueError("Output ID column must be included in columns")
        return cls(path, settings)

    def resource(self, value):
        return (self.path.parent / value).resolve()

    @property
    def metric_key(self):
        return self.settings["metric"]["key"]

    @property
    def best_metric_key(self):
        return "best_" + self.metric_key

    @property
    def selection_description(self):
        direction = "lowest" if self.settings["metric"]["lower_is_better"] else "highest"
        return f"{direction} valid {self.settings['metric']['name']}"

    def is_better(self, candidate, best):
        if self.settings["metric"]["lower_is_better"]:
            return candidate[self.metric_key] < best[self.metric_key]
        return candidate[self.metric_key] > best[self.metric_key]

    def protected_files(self, trial, prompt):
        paths = [trial / "agent_task" / name for name in self.settings["input_files"]]
        paths += [trial / name for name in self.settings["protected_trial_files"]]
        paths += [self.resource(name) for name in self.settings["evaluator"]["source_files"]]
        return list(dict.fromkeys([*paths, self.path, prompt]))

    def evaluate(self, trial, predictions):
        module_name, function_name = self.settings["evaluator"]["callable"].split(":", 1)
        evaluator = getattr(importlib.import_module(module_name), function_name)
        result = evaluator(trial, predictions)
        if self.metric_key not in result:
            raise ValueError(f"Evaluator did not return metric {self.metric_key!r}")
        for output in self.settings["outputs"]:
            id_column = output["id_column"]
            source = trial / "agent_task" / output["ids_from"]
            predicted = predictions / output["file"]
            with source.open(encoding="utf-8-sig", newline="") as stream:
                expected_ids = [row[id_column] for row in csv.DictReader(stream)]
            with predicted.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != output["columns"]:
                    raise ValueError(f"{predicted.name}: expected columns {output['columns']}")
                actual_ids = [row[id_column] for row in reader]
            if actual_ids != expected_ids:
                raise ValueError(f"{predicted.name}: ID order differs from {source.name}")
        return result
