"""Stage progress and opt-in, explicitly filtered LangSmith traces."""

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter


class AgentProgress:
    def __init__(self, args, task):
        self.args = args
        self.task = task
        self.client = None
        self.root = None
        self.lock = threading.Lock()
        self.started = perf_counter()
        self.remote_error_reported = False
        self.secrets = set()
        for name, value in os.environ.items():
            if name.endswith(("_API_KEY", "_ACCESS_TOKEN")) and value.strip():
                for secret in (value, value.strip()):
                    self.secrets.update((secret, repr(secret)[1:-1], json.dumps(secret)[1:-1]))

    def redact(self, value):
        if isinstance(value, dict):
            from model_backends.base import is_secret_key
            return {key: "[REDACTED]" if isinstance(key, str) and is_secret_key(key) else self.redact(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(self.secrets, key=len, reverse=True):
                value = value.replace(secret, "[REDACTED]")
        return value

    def emit(self, event, stage, **details):
        payload = self.redact({
            "event": event, "stage": stage,
            "time": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": round(perf_counter() - self.started, 2),
            **details,
        })
        with self.lock:
            with (self.args.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
            temporary = self.args.output / "progress.tmp"
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            temporary.replace(self.args.output / "progress.json")
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        return payload

    def remote(self, operation):
        try:
            return operation()
        except Exception as error:
            if not self.remote_error_reported:
                self.remote_error_reported = True
                self.emit("tracing_warning", "langsmith", error=f"{type(error).__name__}: {error}")
            return None

    def start(self):
        if not self.args.langsmith:
            return
        from langsmith import Client
        from langsmith.run_trees import RunTree

        def report_error(error):
            def fail():
                raise error
            self.remote(fail)

        self.client = self.remote(lambda: Client(
            api_key=os.environ["LANGSMITH_API_KEY"].strip(),
            timeout_ms=2000, omit_traced_runtime_info=True,
            tracing_error_callback=report_error,
        ))
        if self.client is None:
            return
        self.root = self.remote(lambda: RunTree(
            name=f"A11 {self.task.settings['id']} {self.args.mode}",
            run_type="chain", project_name=self.args.langsmith_project,
            ls_client=self.client,
            inputs={"task": self.task.settings["id"], "mode": self.args.mode,
                    "max_calls": self.args.max_calls, "memory_enabled": self.args.memory},
            extra={"metadata": {"run_dir": str(self.args.output), "model": self.args.model,
                                "output_limit": self.args.max_output_tokens,
                                "run_timeout": self.args.run_timeout}},
            tags=["a11", self.args.mode, self.task.settings["id"]],
        ))
        if self.root is not None:
            self.remote(self.root.post)
            url = self.remote(self.root.get_url)
            info = {"run_id": str(self.root.id), "project": self.args.langsmith_project,
                    "url": url, "content_policy": "Stage metadata, decisions, usage and scores"}
            (self.args.output / "langsmith.json").write_text(json.dumps(info, indent=2) + "\n")
            self.emit("trace_started", "langsmith", **info)

    def heartbeat(self, stop, name, inputs, started, child):
        while not stop.wait(self.args.progress_interval):
            details = {**inputs, "stage_seconds": round(perf_counter() - started, 2)}
            if name == "execute":
                log = self.args.output / f"attempt-{inputs['attempt']:03d}" / "run.log"
                if log.exists():
                    with log.open("rb") as stream:
                        stream.seek(max(0, log.stat().st_size - 2000))
                        details["log_tail"] = stream.read().decode("utf-8", errors="replace")[-1000:]
            self.emit("stage_running", name, **details)
            if child is not None:
                self.remote(lambda: child.add_event({
                    "name": "progress", "time": datetime.now(timezone.utc).isoformat(),
                    "kwargs": {"stage_seconds": details["stage_seconds"]},
                }))
                self.remote(child.patch)

    @contextmanager
    def stage(self, name, **inputs):
        started = perf_counter()
        self.emit("stage_started", name, **inputs)
        child = None
        if self.root is not None:
            child = self.remote(lambda: self.root.create_child(
                name=name, run_type="llm" if name == "generate" else "chain",
                inputs=self.redact(inputs),
            ))
            if child is not None:
                self.remote(child.post)
        stop = threading.Event()
        thread = threading.Thread(target=self.heartbeat, args=(stop, name, inputs, started, child), daemon=True)
        thread.start()
        outputs = {}
        error_text = None
        try:
            yield outputs
        except BaseException as error:
            error_text = self.redact(f"{type(error).__name__}: {error}")
            outputs.update(status="failed", error=error_text)
            raise
        finally:
            stop.set()
            thread.join()
            outputs["stage_seconds"] = round(perf_counter() - started, 3)
            clean = self.redact(outputs)
            self.emit("stage_finished", name, **inputs, **clean)
            if child is not None:
                candidate_error = clean.get("error")
                self.remote(lambda: child.end(outputs=clean, error=error_text or candidate_error))
                self.remote(child.patch)

    def node(self, name, callback):
        def invoke(state):
            attempt = state["calls"] + 1 if name == "generate" else state["calls"]
            with self.stage(name, attempt=attempt, max_calls=self.args.max_calls) as outputs:
                result = callback(state)
                candidate = result.get("latest", {})
                fields = ("status", "parent_attempt", "action", "selection", "error",
                          "prompt_tokens", "output_tokens", "reasoning_tokens", "done_reason",
                          "model_seconds", "execution_seconds", "returned_model", "estimated_cost",
                          self.task.metric_key)
                outputs.update({key: candidate[key] for key in fields if key in candidate})
                if name == "generate" and candidate.get("output_tokens") is not None:
                    outputs["usage_metadata"] = {
                        "input_tokens": candidate.get("prompt_tokens"),
                        "output_tokens": candidate["output_tokens"],
                        "output_token_details": {"reasoning": candidate.get("reasoning_tokens")},
                    }
                return result
        return invoke

    def finish(self, summary):
        fields = ("status", "model_calls", "successful_candidates", "total_seconds", "error")
        outputs = {key: summary[key] for key in fields if key in summary}
        outputs["best_score"] = (summary.get("best") or {}).get(self.task.metric_key)
        self.emit("run_finished", "agent", **outputs)
        if self.root is not None:
            error = summary.get("error")
            if not error and not summary.get("successful_candidates"):
                error = "Run finished without a valid candidate"
            self.remote(lambda: self.root.end(outputs=self.redact(outputs), error=self.redact(error)))
            self.remote(self.root.patch)
        if self.client is not None:
            self.remote(lambda: self.client.flush(timeout=2))
