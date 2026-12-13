"""Read-only loopback probe. Run twice a minute via the operator's cron."""
import fcntl
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

ROOT = Path('/opt/soulcuts/monitoring')
PROBE = Path(__file__).with_name('api_probe.py')


def docker(*args, data=None):
    return subprocess.run(['/usr/bin/docker', *args], input=data, capture_output=True,
                          check=True, timeout=14).stdout.decode().strip()


def identity():
    line = docker('inspect', '--format',
                  '{{.Id}} {{.Image}} {{.State.Health.Status}} {{index .Config.Labels "com.docker.compose.service"}}',
                  'soulcuts-backend-1')
    if not re.fullmatch('[a-f0-9]{64} sha256:[a-f0-9]{64} healthy backend', line):
        raise ValueError('backend not ready')
    return line.split()[:2]


def collect():
    cid, image = identity()
    metrics = docker('run', '--pull=never', '--rm', '-i', '--name', 'soulcuts-api-metrics-probe',
                     '--network', 'container:' + cid, '--cap-drop=ALL', '--read-only',
                     '--security-opt=no-new-privileges', '--user=65534:65534', '--memory=96m',
                     '--pids-limit=12', '--cpus=0.5', '--log-driver=none',
                     '--entrypoint=python', image, '-I', '-B', '-', data=PROBE.read_bytes())
    count = len(metrics.splitlines())
    if not 2 <= count <= 4000 or identity() != [cid, image]:
        raise ValueError('invalid snapshot')
    return (metrics + '\nsoulcuts_api_probe_success 1\n'
            f'soulcuts_api_probe_samples {count}\nsoulcuts_api_probe_timestamp_seconds {int(time.time())}\n')


def publish():
    folder = ROOT / 'spool/metrics'
    try:
        result = collect()
    except Exception:
        result = 'soulcuts_api_probe_success 0\n'
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, mode='w') as f:
        f.write(result)
        os.fchmod(f.fileno(), 0o644)
    os.replace(f.name, folder / 'soulcuts_api.prom')
    return result.startswith('soulcuts_api_probe_success 0')


if __name__ == '__main__':
    with (ROOT / 'api-probe.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise SystemExit(int(publish()))
