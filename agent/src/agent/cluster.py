"""Detect drift in declared Kubernetes ConfigMaps without exposing values."""

import json
import shutil
import subprocess


def changed_keys(declared, live):
    changes = []
    for section in ('data', 'binaryData'):
        left, right = declared.get(section) or {}, live.get(section) or {}
        changes.extend(f'{section}.{key}' for key in sorted(left.keys() | right.keys())
                       if left.get(key) != right.get(key))
    return changes


def objects(raw):
    """kubectl can write adjacent JSON documents or a Kubernetes List."""
    decoder = json.JSONDecoder()
    text = raw.strip()
    while text:
        obj, end = decoder.raw_decode(text)
        yield from obj['items'] if obj.get('kind') == 'List' else (obj,)
        text = text[end:].lstrip()


def inspect_configs(files, env):
    if not shutil.which('kubectl', path=env['PATH']):
        return ''

    def read(*args):
        output = subprocess.run(['kubectl', '--request-timeout=3s', *args, '-o', 'json'],
                                capture_output=True, timeout=5, check=True, env=env)
        return objects(output.stdout.decode())

    notes = []
    candidates = [p for _, p in files if p.suffix in ('.yaml', '.yml')]
    for path in candidates[:10]:
        if path.stat().st_size > 120000 or 'kind: ConfigMap' not in path.read_text(errors='replace'):
            continue
        try:
            rendered = read('create', '--dry-run=client', '--validate=false', '-f', str(path))
            for item in rendered:
                if item.get('kind') != 'ConfigMap':
                    continue
                meta = item['metadata']
                name, namespace = meta['name'], meta.get('namespace', 'default')
                live = next(read('get', 'configmap', name, '-n', namespace), None)
                if not live:
                    continue
                fields = changed_keys(item, live)
                if fields:
                    notes.append(f'WARNING: {path} is STALE for {namespace}/{name}: {fields}. '
                                 'Preserve the live values. Query kubectl get cm before any changes. '
                                 'Update the manifest data from the cluster BEFORE applying it anywhere.')
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            continue
    return '\n'.join(notes)
