"""Run a configured A11 task with one-shot, greedy or tree search on Ollama."""

import argparse
import ast
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from time import monotonic, perf_counter
from typing import TypedDict
from urllib.request import ProxyHandler, Request, build_opener

from task_config import TaskConfig
from tree_search import TreeSearchPolicy, tree_snapshot
from cross_memory import MemoryContext, retrieve
from model_backends.base import ModelProfile, classify_error
from model_backends.factory import create_backend, profile_for
from agent_progress import AgentProgress
from fivepc.io_utils import candidate_env
from process_control import stop_tree

DEFAULT_TASK_CONFIG = Path(__file__).with_name("tasks") / "spooky" / "task.json"
DEFAULT_MEMORY_BANK = Path(__file__).with_name("memory") / "distilled_v1" / "bank.json"


class AgentState(TypedDict):
    calls: int
    latest: dict
    best: dict | None
    history: list[dict]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_prompt(path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".md":
        match = re.search(r"^" + chr(96) * 3 + r"text\s*\n(.*?)^" + chr(96) * 3, text, re.M | re.S)
        if match is None:
            raise ValueError("The Markdown prompt file must contain one text code block.")
        return match.group(1).strip()
    return text.strip()


def extract_code(content):
    blocks = re.findall(r"^" + chr(96) * 3 + r"(?:python|py)?[ \t]*\n(.*?)^" + chr(96) * 3, content, re.M | re.S)
    if len(blocks) > 1:
        raise ValueError("Expected a single Python script, received multiple code blocks.")
    code = blocks[0] if blocks else content
    if not code.strip():
        raise ValueError("The model returned no code in message.content.")
    return code


def fingerprint(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def log_tail(path, limit=4000):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - limit * 4))
        return stream.read().decode("utf-8", errors="replace")[-limit:]


def candidate_cpu_settings(threads):
    if threads is None:
        return {}, []
    cpus = sorted(os.sched_getaffinity(0))[:threads] if hasattr(os, "sched_getaffinity") else []
    value = str(len(cpus) or threads)
    settings = dict.fromkeys((
        "OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
        "BLIS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "LOKY_MAX_CPU_COUNT",
    ), value)
    return settings, cpus


def candidate_command(args, script, data, output, cpus):
    command = [str(args.python), "-I", "-u", "-X", "utf8"]
    if cpus:
        # Set affinity before imports or worker startup. Keep the candidate's CLI contract.
        bootstrap = (
            "import os, runpy, sys; cpus = set(map(int, sys.argv.pop(1).split(','))); "
            "os.sched_setaffinity(0, cpus); sys.argv.pop(0); "
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        command.extend(["-c", bootstrap, ",".join(map(str, cpus))])
    return [*command, str(script), "--data-dir", str(data), "--output-dir", str(output)]


class TaskAgent:
    def __init__(self, args, prompt, protected_files, task=None):
        self.args = args
        self.task = task or TaskConfig.load(getattr(args, "task_config", DEFAULT_TASK_CONFIG))
        self.prompt = prompt
        self.memory = retrieve(
            getattr(args, "memory_bank", DEFAULT_MEMORY_BANK), self.task,
            getattr(args, "memory_top_k", 3), getattr(args, "memory_max_chars", 3000),
            getattr(args, "memory_exclude_competitions", []),
        ) if getattr(args, "memory", False) else MemoryContext.disabled()
        profile_files = [args.model_config] if getattr(args, 'model_config', None) else []
        self.protected_files = list(dict.fromkeys([*protected_files, *self.memory.protected_files, *profile_files]))
        self.source_hashes = fingerprint(self.protected_files)
        self.started = perf_counter()
        self.http = build_opener(ProxyHandler({}))
        self.backend = None
        self.model_info = None
        self.tree_policy = TreeSearchPolicy(
            getattr(args, "tree_min_drafts", 2), getattr(args, "tree_max_debug_depth", 2)
        ) if getattr(args, "mode", None) == "tree" else None

    def api(self, path, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.args.ollama_url.rstrip("/") + path,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        with self.http.open(request, timeout=self.args.model_timeout) as response:
            return json.load(response)

    def model_backend(self):
        if self.backend is None:
            self.backend = create_backend(self.args, lambda path, payload=None: self.api(path, payload))
        return self.backend

    def persist(self, state):
        result = {
            "task_id": self.task.settings["id"],
            "metric_key": self.task.metric_key,
            "metric_name": self.task.settings["metric"]["name"],
            "lower_is_better": self.task.settings["metric"]["lower_is_better"],
            "metric_value": state["best"][self.task.metric_key] if state["best"] else None,
            "mode": self.args.mode,
            "memory": self.memory.report,
            "model_backend": self.model_info,
            "model_calls": state["calls"],
            "max_calls": self.args.max_calls,
            "total_seconds": round(perf_counter() - self.started, 3),
            "successful_candidates": sum(item["status"] == "valid" for item in state["history"]),
            "best": state["best"],
            "history": state["history"],
            "status": "completed" if state["calls"] >= self.args.max_calls and len(state["history"]) >= state["calls"] else "running",
        }
        temporary = self.args.output / "summary.tmp"
        write_json(temporary, result)
        temporary.replace(self.args.output / "summary.json")
        if self.tree_policy:
            tree = tree_snapshot(state["history"], self.task, self.tree_policy, state["best"])
            temporary_tree = self.args.output / "tree.tmp"
            write_json(temporary_tree, tree)
            temporary_tree.replace(self.args.output / "tree.json")

    def generate(self, state):
        number = state["calls"] + 1
        attempt = self.args.output / f"attempt-{number:03d}"
        attempt.mkdir()
        prompt = self.prompt + self.memory.text
        if os.environ.get("A11_FORMAL_DEADLINE"):
            left = max(0, float(os.environ["A11_FORMAL_DEADLINE"]) - perf_counter())
            prompt += f"\n整场策略组现在剩余约 {left:.0f} 秒，训练与预测均计入。\n"

        if getattr(self.args, "candidate_threads", None) is not None:
            prompt += f"\n候选代码的 CPU 线程预算为 {self.args.candidate_threads}，请限制 n_jobs 和 workers，并避免嵌套并行。\n"
        if getattr(self.args, "candidate_timeout_seconds", None) is not None:
            prompt += f"\n单份候选最多运行 {self.args.candidate_timeout_seconds:g} 秒，可能受整组剩余时间缩短。请在时限内完成训练、预测和写文件。\n"

        write_json(attempt / "memory_usage.json", self.memory.report)
        parent = None
        selection = None
        if self.tree_policy:
            selection = self.tree_policy.select(state["history"], self.task)
            write_json(attempt / "selection.json", selection)
            parent = next((node for node in state["history"]
                           if node["attempt"] == selection["parent_attempt"]), None)
            if parent is None and state["calls"]:
                # A new root is an alternative solution, not an edit of a parent.
                # Prior roots are shown only to encourage different approaches.
                drafts = []
                for node in state["history"]:
                    if node.get("parent_attempt") is None:
                        path = Path(node["directory"]) / "solve.py"
                        drafts.append({"attempt": node["attempt"],
                                       "code_excerpt": path.read_text(encoding="utf-8")[:4000]
                                       if path.is_file() else ""})
                prompt += (
                    "\n\n这是树搜索的新草稿分支。请从头独立选择另一种模型或特征方案，"
                    "不要逐行修补已有代码。以下已有草稿仅供避免重复，仍须遵循原始输入输出协议。\n"
                    + json.dumps(drafts, ensure_ascii=False, indent=2)
                    + "\n回复只包含一份完整 Python 脚本。\n"
                )
        elif state["calls"]:
            latest = state["latest"]
            parent = latest if latest["status"] != "valid" else state["best"]
        if parent is not None:
            code_file = Path(parent["directory"]) / "solve.py"
            response_file = Path(parent["directory"]) / "response.txt"
            previous = code_file.read_text(encoding="utf-8") if code_file.is_file() else (
                response_file.read_text(encoding="utf-8") if response_file.is_file() else ""
            )
            feedback = json.dumps({
                "latest_attempt": state["latest"],
                **({"selected_attempt": parent, "selection": selection} if self.tree_policy else {}),
                self.task.best_metric_key: state["best"][self.task.metric_key] if state["best"] else None,
            }, ensure_ascii=False, indent=2)
            prompt += (
                self.task.settings["feedback_instruction"]
                + f"当前草稿\n<previous_code>\n{previous}\n</previous_code>\n"
                f"实际反馈\n<feedback>\n{feedback}\n</feedback>\n"
            )
        backend = self.model_backend()
        request = backend.request(prompt)
        write_json(attempt / "request.json", request)
        candidate = {
            "attempt": number, "directory": str(attempt),
            "parent_attempt": parent["attempt"] if parent else None,
            "status": "generated", self.task.metric_key: None,
        }
        if self.tree_policy:
            candidate.update(
                action=selection["action"], selection=selection,
                depth=parent.get("depth", 0) + 1 if parent else 0,
                debug_depth=parent.get("debug_depth", 0) + 1
                if selection["action"] == "repair" else 0,
            )
        started = perf_counter()
        transport = {"request_attempts": 1, "implicit_retries": 0, "status": "started"}
        write_json(attempt / "model_requests.json", transport)
        try:
            response = backend.generate(request)
            transport['status'] = 'response_received'
            write_json(attempt / "response.json", response.raw)
            write_json(attempt / "normalized_response.json", response.normalized())
            content = response.text
            (attempt / "response.txt").write_text(content, encoding="utf-8")
            if response.error:
                raise ValueError(response.error)
            candidate["prompt_tokens"] = response.input_tokens
            candidate["output_tokens"] = response.output_tokens
            candidate["reasoning_tokens"] = response.reasoning_tokens
            candidate["done_reason"] = response.finish_reason
            candidate["tokens_per_second"] = response.tokens_per_second
            candidate["estimated_cost"] = response.estimated_cost
            candidate["returned_model"] = response.returned_model
            code = extract_code(content)
            (attempt / "solve.py").write_text(code, encoding="utf-8")
            if self.tree_policy:
                candidate["code_sha256"] = hashlib.sha256(code.encode("utf-8")).hexdigest()
            ast.parse(code)
        except Exception as error:
            candidate["status"] = "generation_failed"
            candidate["error"] = backend.profile.redact(f"{type(error).__name__}: {error}")
            transport['error'] = candidate['error']
            transport['error_type'] = classify_error(error) if transport['status'] == 'started' else 'candidate_validation'
            if transport['status'] == 'started': transport['status'] = 'request_failed'
        candidate["model_seconds"] = round(perf_counter() - started, 3)
        transport['elapsed_seconds'] = candidate['model_seconds']
        write_json(attempt / "model_requests.json", transport)
        if transport.get("status") == "request_failed":
            raise RuntimeError("API request failed; stop without implicit retry. Inspect model_requests.json")
        print(json.dumps({"event": "generated", **candidate}, ensure_ascii=False), flush=True)
        return {"calls": number, "latest": candidate}

    def execute(self, state):
        candidate = dict(state["latest"])
        if candidate["status"] != "generated":
            return {"latest": candidate}
        attempt = Path(candidate["directory"])
        task = attempt / "data"
        task.mkdir()
        for name in self.task.settings["input_files"]:
            shutil.copyfile(self.args.trial / "agent_task" / name, task / name)
        output = attempt / "predictions"
        output.mkdir()
        working = attempt / "work"
        working.mkdir()
        started = monotonic()
        threads = getattr(self.args, "candidate_threads", None)
        configured_timeout = getattr(self.args, "candidate_timeout_seconds", None)
        timeout = min(self.args.run_timeout, configured_timeout) if configured_timeout is not None else self.args.run_timeout
        deadline = float(os.environ.get("A11_FORMAL_DEADLINE", "inf"))
        candidate_deadline = min(started + timeout, deadline)
        timeout_source = "group_wall_budget" if deadline <= started + timeout else "candidate_execution"
        thread_env, cpus = candidate_cpu_settings(threads)
        command = candidate_command(self.args, attempt / "solve.py", task, output, cpus)
        effective_timeout = max(0.0, candidate_deadline - started)
        write_json(attempt / "execution.json", {
            "argv": command, "cwd": str(working), "candidate_threads": threads,
            "thread_environment": thread_env, "cpu_affinity": cpus or None,
            "candidate_timeout_seconds": configured_timeout,
            "effective_timeout_seconds": effective_timeout, "timeout_source": timeout_source,
        })
        candidate["effective_timeout_seconds"] = effective_timeout
        log_path = attempt / "run.log"
        try:
            with log_path.open("w", encoding="utf-8") as log:
                if monotonic() >= candidate_deadline:
                    raise subprocess.TimeoutExpired(command, effective_timeout)
                process = subprocess.Popen(
                    command, cwd=working, stdout=log, stderr=subprocess.STDOUT,
                    env={**candidate_env(os.environ), **thread_env}, start_new_session=os.name != "nt",
                )
                try:
                    candidate["returncode"] = process.wait(timeout=max(0.0, candidate_deadline - monotonic()))
                    candidate["status"] = "executed" if process.returncode == 0 else "execution_failed"
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    stop_tree(process)
                    raise
        except subprocess.TimeoutExpired:
            candidate["status"] = "execution_timeout"
            candidate["timeout_source"] = timeout_source
            candidate["error"] = f"Candidate execution exceeded {effective_timeout:.3f} seconds ({timeout_source})."
        except OSError as error:
            candidate["status"] = "execution_failed"
            candidate["error"] = f"{type(error).__name__}: {error}"
        candidate["execution_seconds"] = round(monotonic() - started, 3)
        if log_path.is_file():
            candidate["run_log_tail"] = log_tail(log_path)
        return {"latest": candidate}

    def evaluate(self, state):
        candidate = dict(state["latest"])
        attempt = Path(candidate["directory"])
        if fingerprint(self.protected_files) != self.source_hashes:
            raise RuntimeError("A protected task input, configuration, prompt or evaluator changed during execution.")
        if candidate["status"] == "executed":
            try:
                result = self.task.evaluate(self.args.trial, attempt / "predictions")
                candidate.update(result, status="valid")
            except (ValueError, OSError, KeyError, ZeroDivisionError) as error:
                candidate["status"] = "grading_failed"
                candidate["error"] = f"{type(error).__name__}: {error}"
        write_json(attempt / "result.json", candidate)
        best = state["best"]
        if candidate["status"] == "valid" and (
            best is None or self.task.is_better(candidate, best)
        ):
            best = candidate
        update = {"latest": candidate, "best": best, "history": [*state["history"], candidate]}
        self.persist({**state, **update})
        print(json.dumps({
            "event": "evaluated", "attempt": candidate["attempt"], "status": candidate["status"],
            self.task.metric_key: candidate[self.task.metric_key],
            self.task.best_metric_key: best[self.task.metric_key] if best else None,
        }, ensure_ascii=False), flush=True)
        return update


# Preserve imports used by the earlier diagnostic replay script.
SpookyAgent = TaskAgent


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("oneshot", "greedy", "tree"), required=True)
    parser.add_argument("--task-config", type=Path, default=DEFAULT_TASK_CONFIG)
    parser.add_argument("--trial", type=Path, help="Override the task's default data directory")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", action="store_true", help="Resume a stage checkpoint without retrying consumed generation requests")
    parser.add_argument("--prompt", type=Path, help="Override the task's default prompt file")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    parser.add_argument("--model", default="qwen3.5:9b-q4_K_M")
    parser.add_argument("--model-config", type=Path, help="Model backend/profile; overrides identity and default generation parameters")
    parser.add_argument("--check-model-config", action='store_true', help="Validate effective parameters without network/model calls")
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--tree-min-drafts", type=int, default=2)
    parser.add_argument("--tree-max-debug-depth", type=int, default=2)
    parser.add_argument("--memory", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--memory-bank", type=Path, default=DEFAULT_MEMORY_BANK)
    parser.add_argument("--memory-top-k", type=int, default=3)
    parser.add_argument("--memory-max-chars", type=int, default=3000)
    parser.add_argument("--memory-exclude-competitions", nargs="*", default=[])
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--think", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--temperature", type=float, default=0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model-timeout", type=float, default=600)
    parser.add_argument("--run-timeout", type=float, default=120)
    parser.add_argument("--candidate-threads", type=int)
    parser.add_argument("--candidate-timeout-seconds", type=float)
    parser.add_argument("--langsmith", action=argparse.BooleanOptionalAction,
                        default=os.environ.get("LANGSMITH_TRACING", "").lower() == "true")
    parser.add_argument("--langsmith-project", default=os.environ.get("LANGSMITH_PROJECT", "A11-PC39"))
    parser.add_argument("--progress-interval", type=float, default=10,
                        help="Seconds between stage heartbeat messages")
    args = parser.parse_args()
    if args.candidate_threads is not None and args.candidate_threads < 1:
        parser.error("candidate-threads must be positive")
    timeout = args.candidate_timeout_seconds
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        parser.error("candidate-timeout-seconds must be positive and finite")
    if args.progress_interval <= 0:
        parser.error("progress-interval must be positive")
    if args.langsmith and not args.check_model_config and not os.environ.get("LANGSMITH_API_KEY", "").strip():
        parser.error("Set LANGSMITH_API_KEY in this terminal before using --langsmith")
    if args.model_config:
        explicit_flags = {value.split('=',1)[0] for value in sys.argv[1:] if value.startswith('--')}
        if explicit_flags & {'--model','--ollama-url'}:
            parser.error('Model identity/URL come from --model-config; do not also pass --model or --ollama-url')
        try:
            args.model_config = args.model_config.expanduser().resolve()
            ModelProfile.load(args.model_config).apply(args, explicit_flags)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f'Invalid model configuration: {error}')
    args.max_calls = args.max_calls if args.max_calls is not None else (1 if args.mode == "oneshot" else 3)
    if args.max_calls < 1 or (args.mode == "oneshot" and args.max_calls != 1):
        parser.error("oneshot requires exactly 1 call; greedy/tree require at least 1 call")
    if args.tree_min_drafts < 1 or args.tree_max_debug_depth < 0:
        parser.error("tree-min-drafts must be positive and tree-max-debug-depth nonnegative")
    if args.memory_top_k < 1 or args.memory_max_chars < 0:
        parser.error("memory-top-k must be positive and memory-max-chars nonnegative")
    args.memory_bank = args.memory_bank.expanduser().resolve()
    if args.memory and not args.memory_bank.is_file():
        parser.error(f"Missing memory bank: {args.memory_bank}")
    if args.mode == "tree":
        args.tree_min_drafts = min(args.tree_min_drafts, args.max_calls)
    if min(args.context, args.max_output_tokens, args.model_timeout, args.run_timeout) <= 0:
        parser.error("Context, output tokens, and timeouts must be positive.")
    args.task_config = args.task_config.expanduser().resolve()
    try:
        task = TaskConfig.load(args.task_config)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"Invalid task configuration: {error}")
    args.trial = (args.trial or task.resource(task.settings["trial"])).resolve()
    # Keep the venv entry point: resolving its symlink selects the system Python
    # and loses the venv's installed packages in candidate subprocesses.
    args.python = Path(os.path.abspath(args.python.expanduser()))
    args.prompt = (args.prompt or task.resource(task.settings["prompt"])).resolve()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    args.output = (args.output or Path("runs") / f"week2-agent-{args.mode}-{stamp}").resolve()
    return args


def main():
    args = arguments()
    if args.check_model_config:
        backend = create_backend(args, None)
        parameters = backend.parameters() if hasattr(backend, 'parameters') else backend.request('<prompt omitted>')
        print(json.dumps({'profile':backend.profile.snapshot(),'effective_parameters':parameters}, ensure_ascii=False, indent=2))
        return 0
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError:
        raise SystemExit("Install the agent dependency with: python -m pip install -r requirements-agent.txt")
    task = TaskConfig.load(args.task_config)
    protected = task.protected_files(args.trial, args.prompt)
    for path in [*protected, args.prompt, args.python]:
        if not path.is_file():
            raise SystemExit(f"Missing file: {path}")
    prompt = read_prompt(args.prompt)
    from agent_checkpoint import checkpoint, restore
    if not args.resume:
        args.output.mkdir(parents=True, exist_ok=False)
    agent = TaskAgent(args, prompt, protected, task=task)
    progress = AgentProgress(args, task)
    initial = {"calls": 0, "latest": {}, "best": None, "history": []}
    entry_stage = "generate"
    if args.resume:
        initial, entry_stage = restore(args, agent, fingerprint)
    agent.persist(initial)
    write_json(args.output / "memory_context.json", {**agent.memory.report,
               "injected_text": agent.memory.text})
    try:
        progress.start()
        backend = agent.model_backend()
        write_json(args.output / 'model_profile.json', backend.profile.snapshot())
        with progress.stage("preflight") as preflight:
            agent.model_info = backend.preflight()
            preflight["status"] = "ready"
        # Check the exact interpreter and isolation flags used for candidates
        # before spending any model calls on an unusable execution environment.
        with progress.stage("environment_check") as environment:
            check = subprocess.run(
                [str(args.python), "-I", "-X", "utf8", "-c",
                 "import json,sys,numpy,pandas,sklearn; "
                 "print(json.dumps({'executable':sys.executable,'prefix':sys.prefix,"
                 "'numpy':numpy.__version__,'pandas':pandas.__version__,"
                 "'sklearn':sklearn.__version__}))"],
                capture_output=True, text=True, timeout=30,
            )
            environment["returncode"] = check.returncode
            write_json(args.output / "execution_environment.json", {
                "python": str(args.python), "returncode": check.returncode,
                "stdout": check.stdout, "stderr": check.stderr,
            })
            if check.returncode:
                raise RuntimeError(f"Candidate Python dependency preflight failed: {check.stderr}")
        write_json(args.output / "config.json", {
            **{key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()},
            "langgraph_version": importlib.metadata.version("langgraph"),
            "python_version": sys.version,
            "model_metadata": agent.model_info['model_metadata'],
            "ollama_version": agent.model_info.get('ollama_version'),
            "model_backend": agent.model_info,
            "source_sha256": agent.source_hashes,
            "execution_isolation": "Fresh subprocess and working directory, no OS sandbox",
            "task_id": task.settings["id"],
            "selection": task.selection_description,
            "search_policy": "bounded-draft-debug-improve-v1" if agent.tree_policy else args.mode,
            "memory": agent.memory.report,
        })
        write_json(args.output / "task_config.json", {
            "source": str(task.path), "settings": task.settings,
            "effective_trial": str(args.trial), "effective_prompt": str(args.prompt),
        })
        (args.output / "prompt.txt").write_text(prompt, encoding="utf-8")
        checkpoint(args.output, initial, entry_stage)
        def checked_node(name, callback, next_stage):
            invoke = progress.node(name, callback)
            def run(state):
                result = invoke(state)
                checkpoint(args.output, {**state, **result}, next_stage)
                return result
            return run
        graph = StateGraph(AgentState)
        graph.add_node("generate", checked_node("generate", agent.generate, "execute"))
        graph.add_node("execute", checked_node("execute", agent.execute, "evaluate"))
        graph.add_node("evaluate", checked_node("evaluate", agent.evaluate, "generate"))
        graph.add_edge(START, entry_stage)
        graph.add_edge("generate", "execute")
        graph.add_edge("execute", "evaluate")
        graph.add_conditional_edges("evaluate", lambda state: "generate" if state["calls"] < args.max_calls else END)
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            final = initial if initial["calls"] >= args.max_calls and entry_stage == "generate" else graph.compile().invoke(initial, {"recursion_limit": args.max_calls * 3 + 10})
        print(f"Results: {args.output / 'summary.json'}", flush=True)
        return 0 if final["best"] else 1
    except (Exception, KeyboardInterrupt) as error:
        error_text = agent.model_backend().profile.redact(f"{type(error).__name__}: {error}")
        write_json(args.output / "runner_error.json", {"error": error_text})
        summary_file = args.output / "summary.json"
        summary = json.loads(summary_file.read_text(encoding="utf-8"))
        summary.update(status="runner_failed", error=error_text,
                       total_seconds=round(perf_counter() - agent.started, 3))
        write_json(summary_file, summary)
        print(f"Agent stopped: {error_text}. Logs: {args.output}", file=sys.stderr, flush=True)
        return 2
    finally:
        summary = json.loads((args.output / "summary.json").read_text(encoding="utf-8"))
        progress.finish(summary)


if __name__ == "__main__":
    raise SystemExit(main())
