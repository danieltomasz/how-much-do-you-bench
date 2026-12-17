"""Collect a bounded, reproducible snapshot of the task workspace."""

import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path


EXCLUDE = {'node_modules', 'target', 'dist', 'build', '__pycache__', 'dbt_packages', 'venv', 'logs'}
SOURCE = {'.py', '.sql', '.sh', '.tf', '.yml', '.yaml', '.md', '.toml', '.hcl', '.conf', '.ini'}


def clip(text, size):
    if len(text) <= size:
        return text
    return text[:size * 2 // 3] + '\n... omitted ...\n' + text[-(size // 3):]


def task_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('GATEWAY_', 'OPENAI_', 'ANTHROPIC_', 'SUBMISSION_', 'TRAJECTORY_', 'MCP_CONFIG'))}
    # uv run prepends its own Python, which cannot import task libraries.
    venv = env.pop('VIRTUAL_ENV', '')
    env['PATH'] = ':'.join(p for p in env['PATH'].split(':') if p != venv + '/bin' or not venv)
    env.update(PAGER='cat', GIT_PAGER='cat', NO_COLOR='1')
    return env


def run(command, timeout=90, limit=6000):
    """Keep the beginning and the error tail. Stop all children on timeout."""
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(['bash', '-e', '-o', 'pipefail', '-c', command], env=task_env(),
                                stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            status = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            status = 'timeout'
        size = output.tell()
        output.seek(0)
        data = output.read(limit)
        if size > limit:
            output.seek(-limit // 3, 2)
            data = data[:limit * 2 // 3] + b'\n... omitted ...\n' + output.read()
        text = data.decode(errors='replace').strip()
        text = re.sub(r'\x1b\[[0-9;]*m', '', text)
        return f'exit={status}\n{text}'


def snapshot(instruction, budget=14000):
    files, paths = [], []
    def relevance(name):
        if name in instruction:
            return 0, name
        if name in ('src', 'docs', 'tests', 'dags', 'models', 'app', 'config') or Path(name).suffix in SOURCE:
            return 1, name
        return 2, name
    for directory, dirs, names in os.walk('.'):
        base = Path(directory)
        dirs[:] = sorted((d for d in dirs if not d.startswith('.') and d not in EXCLUDE), key=relevance)
        if len(dirs) > 16 or len(base.parts) >= 5:
            paths.append(f'{base}/ ({len(dirs)} dirs: {dirs[:2]} ... {dirs[-1:]})')
            dirs[:] = [d for d in dirs if relevance(d)[0] < 2] + [d for d in dirs if relevance(d)[0] == 2][:1] if len(base.parts) < 5 else []
        for name in sorted(names, key=relevance)[:60]:
            p = base / name
            if name.startswith('.') or p.is_symlink() or not p.is_file():
                continue
            size = p.stat().st_size
            paths.append(f'{p} {size}')
            if re.search(r'password|secret|credential|private.key|^id_rsa', name, re.I):
                continue
            if p.suffix in SOURCE or name in ('Dockerfile', 'Makefile', 'README', 'requirements.txt'):
                priority = 0 if name in instruction else 1
                if name.startswith(('generate_', 'seed_')):
                    priority = 3
                files.append((priority, p))
            elif p.suffix in ('.csv', '.tsv', '.txt', '.json', '.jsonl'):
                files.append((2, p))
        if len(paths) > 120:
            break
    parts = ['Workspace (bytes)\n' + clip('\n'.join(paths), 1800)]
    for db in sorted(Path('.').glob('*.duckdb'))[:2]:
        if db.is_file() and not db.is_symlink():
            import shlex
            parts.append(f'{db} schema\n' + run(f'duckdb -readonly {shlex.quote(str(db))} .schema', 6, 1800))
    for rank, path in sorted(files):
        if budget < 300:
            break
        cap = min(budget, [5500, 3600, 650, 950][rank])
        try:
            with path.open('rb') as handle:
                raw = handle.read(cap + 1)
        except OSError:
            continue
        if b'\x00' in raw:
            continue
        content = raw[:cap].decode(errors='replace').strip()
        if len(raw) > cap:
            content += '\n[partial]'
        parts.append(f'--- {path}\n{content}')
        budget -= len(content) + 32
    if re.search(r'kubectl|kubernetes|\bk8s\b', instruction, re.I):
        from .cluster import inspect_configs
        notes = inspect_configs(files, task_env())
        if notes:
            parts.append(notes)
    return '\n'.join(parts)
