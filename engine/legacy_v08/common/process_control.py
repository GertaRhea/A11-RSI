"""Stop the candidate or Agent subprocess and its descendants."""
import os
import signal
import subprocess
from pathlib import Path


def descendants(pid):
    """Find child sessions too; old candidate execution creates its own process group."""
    found = set()
    todo = [pid]
    while todo:
        current = todo.pop()
        task_dir = Path('/proc') / str(current) / 'task'
        if not task_dir.exists():
            continue
        for task in task_dir.iterdir():
            try:
                children = [int(x) for x in (task / 'children').read_text().split()]
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            for child in children:
                if child not in found:
                    found.add(child)
                    todo.append(child)
    return found


def stop_tree(process):
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except OSError:
            if process.poll() is None:
                process.kill()
        if process.poll() is None:
            process.kill()
    else:
        # Capture all descendants before stopping them; child training sessions escape
        # a simple killpg(agent_pid). SIGSTOP prevents normal forks while cleaning up.
        try:
            os.kill(process.pid, signal.SIGSTOP)
        except ProcessLookupError:
            pass
        children = set()
        while new_children := descendants(process.pid) - children:
            for pid in new_children:
                try:
                    os.kill(pid, signal.SIGSTOP)
                except ProcessLookupError:
                    pass
            children.update(new_children)
        for pid in sorted(children, reverse=True):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()
