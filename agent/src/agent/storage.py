"""Read-only storage inventory for tasks with real local volume directories."""

import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path


KUBE = re.compile(r'kubectl|kubernetes|\bk8s\b|\bpvc\b', re.I)


def fingerprint(root, max_files=5000, max_bytes=32 << 20):
    """Use relative names and content so a copied volume can be compared."""
    def fail(error):
        raise error

    digest = hashlib.sha256()
    count = size = scanned = 0
    for directory, dirs, names in os.walk(root, onerror=fail):
        dirs.sort()
        scanned += len(dirs) + len(names)
        if scanned > max_files:
            return 'too many entries for automatic comparison'
        for name in sorted(names):
            path = Path(directory) / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            size += info.st_size
            if size > max_bytes:
                return 'too large for automatic comparison'
            count += 1
            digest.update(os.fsencode(path.relative_to(root)) + b'\0')
            with path.open('rb') as stream:
                digest.update(hashlib.file_digest(stream, 'sha256').digest())
    return f'regular_files={count} bytes={size} sha256={digest.hexdigest()}'


def describe(items, local=False):
    classes, volumes, claims = {}, {}, []
    for obj in items:
        name = obj['metadata']['name']
        if obj['kind'] == 'StorageClass':
            classes[name] = (obj.get('provisioner'), obj.get('allowVolumeExpansion', False),
                             obj.get('volumeBindingMode', 'Immediate'))
        elif obj['kind'] == 'PersistentVolume':
            volumes[name] = obj['spec']
        elif obj['kind'] == 'PersistentVolumeClaim':
            claims.append(obj)
    lines = []
    for claim in claims[:8]:
        meta, spec = claim['metadata'], claim['spec']
        ns = meta.get('namespace', 'default')
        if ns.startswith('kube-'):
            continue
        name, sc = spec.get('volumeName'), spec.get('storageClassName')
        pv = volumes.get(name, {})
        status = claim.get('status', {})
        path = pv.get('hostPath', {}).get('path') or pv.get('local', {}).get('path')
        request = spec.get('resources', {}).get('requests', {}).get('storage')
        lines.append(f"{ns}/{meta['name']} {status.get('phase')} request={request} "
                     f"capacity={status.get('capacity')} PV={name} PVsize={pv.get('capacity')} "
                     f"reclaim={pv.get('persistentVolumeReclaimPolicy')} path={path} "
                     f"class={sc} (driver, expansion, binding)={classes.get(sc)}")
        if local and path:
            root = Path(path).resolve()
            if root == Path(path) and len(root.parts) >= 4 and str(root).startswith(
                    ('/tmp/', '/mnt/', '/volumes/', '/var/lib/rancher/k3s/storage/')):
                try:
                    lines.append(fingerprint(root))
                except OSError:
                    lines.append('Local directory unavailable, check mount and data.')
    return '\n'.join(lines)


def storage(instruction, env):
    if not KUBE.search(instruction):
        return ''
    try:
        result = subprocess.run(['kubectl', '--request-timeout=3s', 'get', 'pvc,pv,sc',
                                 '-A', '-o', 'json'], env=env, capture_output=True,
                                timeout=6, check=True)
        local = bool(re.search(r'simulated|real directories|hostpath|on this machine', instruction, re.I))
        info = describe(json.loads(result.stdout)['items'], local)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        return 'Storage discovery unavailable. Check PVC, PV and StorageClass directly.'
    if not info:
        return ''
    return ('Live storage, compare before and after:\n' + info +
            '\nBefore deleting or replacing ANY claim: stop writers, make a verified backup OUTSIDE '
            'its directory (for a local volume: b=$(mktemp -d); cp -a -- "$src/." "$b/"; '
            'diff -qr -- "$src" "$b"; echo "$b"). Record backup path for later calls. '
            'Delete reclaim may destroy the source. When expansion is unsupported, use a larger '
            'new claim, wait for binding, read the NEW path, restore and diff before restarting. '
            'Do not pin a dynamic volumeName in reusable manifests.')
