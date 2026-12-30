"""Cancellation and cleanup for a trusted evaluation worker."""

import os
import signal
import subprocess
from contextlib import contextmanager

from .core import save


def run_worker(command, *, cwd, env, timeout):
    if os.name == "nt":
        return subprocess.run(command, cwd=cwd, env=env, timeout=timeout, capture_output=True, check=True)
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as worker:
        try:
            stdout, stderr = worker.communicate(timeout=timeout)
        except BaseException:
            try:
                os.killpg(worker.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                worker.communicate(timeout=.3)
            except subprocess.TimeoutExpired:
                pass
            finally:
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                worker.wait()
            raise
    result = subprocess.CompletedProcess(command, worker.returncode, stdout, stderr)
    result.check_returncode()
    return result


@contextmanager
def record_cancellation(checkpoint, evaluation, budget, previous_calls):
    try:
        yield
    except KeyboardInterrupt:
        if checkpoint.path.exists():
            envelope = checkpoint.restore()
            state = envelope["state"]
            calls = previous_calls + len(state["ledger"])
            if (evaluation / "evaluation.json").is_file():
                boundary = "done"
                next_action = "inspect_completed_evaluation"
            elif state.get("policy"):
                boundary = "policy_scored"
                next_action = "resume_saved_evaluation"
            elif state.get("frozen"):
                boundary = "level_frozen"
                next_action = "resume_saved_evaluation"
            elif state.get("pending"):
                boundary = state["pending"]["state"]
                next_action = "resume_saved_evaluation"
            else:
                boundary = "attempt_committed" if state["attempts"] else "initialized"
                next_action = "resume_saved_evaluation"
            value = {"status": "cancelled", "last_saved_boundary": boundary,
                     "checkpoint_sequence": envelope["seq"], "requests_reserved": calls,
                     "requests_remaining": max(0, budget["max_calls"] - calls),
                     "actions_remaining": max(0, budget["max_actions"] - state["actions"]),
                     "original_deadline": state["deadline"],
                     "next_action": next_action}
            save(evaluation / "cancellation.json", value)
        raise


def raise_cancel(signum, frame):
    raise KeyboardInterrupt
