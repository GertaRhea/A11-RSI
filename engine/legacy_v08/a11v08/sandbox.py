"""Run generated candidates with an isolated filesystem and network on Linux."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common.process_control import stop_tree


def base_command():
    binary = shutil.which('bwrap')
    if sys.platform != 'linux' or not binary:
        raise ValueError('Linux bubblewrap is required for generated candidates')
    args = [binary, '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/work',
            '--chdir', '/work', '--setenv', 'HOME', '/work', '--setenv', 'PATH', '/usr/bin:/bin',
            '--setenv', 'PYTHONDONTWRITEBYTECODE', '1']
    for system in ('/usr', '/bin', '/lib', '/lib64', '/etc/ld.so.cache'):
        if Path(system).exists():
            args.extend(('--ro-bind', system, system))
    python = Path(os.path.abspath(sys.executable))  # Keep the venv entry point.
    if sys.prefix != sys.base_prefix:
        for root in {sys.prefix, sys.base_prefix}:
            root = Path(os.path.abspath(root))
            if not root.is_relative_to('/usr'):
                args.extend(('--ro-bind', str(root), str(root)))
    elif not python.is_relative_to('/usr'):
        raise ValueError('Use system Python or a dedicated v08 virtual environment')
    return args, str(python)


def probe():
    args, python = base_command()
    check = ('import os,sys; assert os.listdir("/work")==[]; '
             'assert not os.path.exists(sys.argv[1]); '
             'assert not any(x in os.environ for x in ("OPENROUTER_API_KEY","DEEPSEEK_API_KEY","KAGGLE_KEY")); '
             'assert open("/proc/net/route").read().count("\\n") == 1')
    with tempfile.TemporaryDirectory() as temp:
        marker = Path(temp) / 'private-probe.txt'
        marker.write_text('synthetic isolation probe', encoding='utf-8')
        result = subprocess.run([*args, python, '-I', '-c', check, str(marker)], timeout=15,
                                capture_output=True, env={'PATH': '/usr/bin:/bin'})
    if result.returncode:
        raise ValueError('Linux isolation preflight failed: ' + result.stderr.decode(errors='replace').strip())


def execute(code, data, output, log, timeout, threads, credential_canary=False):
    args, python = base_command()
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
                 'OMP_THREAD_LIMIT', 'NUMEXPR_NUM_THREADS'):
        args.extend(('--setenv', name, str(threads)))
    cpus = ','.join(map(str, sorted(os.sched_getaffinity(0))[:threads]))
    bootstrap = ('import os,runpy,sys; os.sched_setaffinity(0,set(map(int,sys.argv.pop(1).split(",")))); '
                 'sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name="__main__")')
    command = [*args, '--ro-bind', str(code), '/solve.py', '--ro-bind', str(data), '/input',
               '--bind', str(output), '/output', python, '-I', '-u', '-c', bootstrap, cpus,
               '/solve.py', '--data-dir', '/input', '--output-dir', '/output']
    env={'PATH':'/usr/bin:/bin'}
    if credential_canary:
        import uuid
        env.update(OPENROUTER_API_KEY=uuid.uuid4().hex,DEEPSEEK_API_KEY=uuid.uuid4().hex)
    started = time.monotonic()
    with log.open('wb') as handle:
        proc = subprocess.Popen(command, stdout=handle, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True)
        try:
            status = 'executed' if proc.wait(timeout=timeout) == 0 else 'execution_failed'
        except subprocess.TimeoutExpired:
            stop_tree(proc)
            status = 'execution_timeout'
        except BaseException:
            stop_tree(proc)
            raise
    return {'status': status, 'execution_seconds': time.monotonic() - started}
