"""Image-only rollout under deploy.sh's release lock. Never runs migrations."""
import os
from pathlib import Path
import runpy
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
APP = Path(os.environ['APP_DIR'])
ROUTING = APP / 'routing'
ACTIVE = ROUTING / 'active'
PENDING = ROUTING / 'pending'
OWNER = 'booking-sms-reminders'
IMAGES = runpy.run_path(str(ROOT / 'scripts/verify-deployed-images.py'))
PATHS = {'backend': '/api/v1/public/products', 'public-site': '/',
         'blog': '/blog/', 'shop': '/shop/catalog', 'admin-app': '/'}


def compose(root, *args, timeout=180):
    subprocess.run(['docker', 'compose', '--project-name', os.environ['COMPOSE_PROJECT_NAME'],
                    '--env-file', str(root / 'versions/production.env'), '-f',
                    str(root / 'docker-compose.prod.yml'), *args], check=True, timeout=timeout)


def plan(old):
    for file in ('docker-compose.prod.yml', 'caddy/Caddyfile'):
        if (old / file).read_bytes() != (ROOT / file).read_bytes():
            sys.exit('Shared infrastructure changed. Use a separate runtime release.')
    keys = {IMAGES['SERVICES'][s] for s in PATHS}

    def settings(root):
        path = root / 'versions/production.env'
        pins = IMAGES['pins'](path)
        for key in pins:
            os.environ.pop(key, None)
        return pins, [line for line in path.read_text().splitlines()
                      if line.strip() and not line.startswith('#') and line.partition('=')[0] not in keys]

    before, base = settings(old)
    after, target = settings(ROOT)
    if base != target or any(not re.fullmatch(r'[^@\s]+@sha256:[0-9a-f]{64}', after[k]) for k in keys):
        sys.exit('Only immutable application image changes are allowed.')
    return [s for s in PATHS if before[IMAGES['SERVICES'][s]] != after[IMAGES['SERVICES'][s]]]


def ready(root, services, suffix='', drain_until=0):
    # Probe the candidate directly from the ingress network before publishing it.
    urls = []
    for service in services:
        host = service + suffix
        if service == 'backend':
            host = 'api-ingress-green' if suffix else 'api-ingress-backend'
            urls.append(f'http://{host}:8000/api/v1/public/health')
        port = 8000 if service == 'backend' else 3000
        urls.append(f'http://{host}:{port}{PATHS[service]}')
    for attempt in range(3):
        if attempt:
            # Keep probes spaced and always verify again after the drain window.
            delay = max(1, drain_until - time.monotonic()) if attempt == 2 else 1
            time.sleep(delay)
        compose(root, 'exec', '-T', 'caddy', 'sh', '-ec',
                'for url do wget -Y off -T 6 -qO /dev/null "$url" || exit 1; done',
                'probe', *urls, timeout=45)


def verify(root):
    subprocess.run(['bash', 'scripts/verify-release-runtime.sh', str(root)],
                   cwd=root, check=True, timeout=150)


def start(root, services):
    compose(root, 'up', '-d', '--no-deps', '--pull', 'never', '--wait',
            '--wait-timeout', '120', *services, timeout=260)


def ingress():
    # Probe the local TLS listener with the real Host and SNI, bypassing CDN and DNS.
    for host, path in [('soulcuts.com.ua', '/shop/catalog'), ('soulcuts.com.ua', '/sitemap.xml'),
                       ('soulcuts.com.ua', '/api/v1/public/products'), ('admin.soulcuts.com.ua', '/')]:
        result = subprocess.run(['curl', '--noproxy', '*', '--silent', '--show-error',
                                 '--max-time', '10', '--resolve', f'{host}:443:127.0.0.1',
                                 '--output', '/dev/null', '--write-out', '%{http_code}',
                                 f'https://{host}{path}'], check=True, stdout=subprocess.PIPE, text=True)
        if result.stdout != '200':
            raise RuntimeError(f'Ingress failed for {host}{path}: {result.stdout}')


def check_switch(root, changed, suffix=''):
    # Routing already changed. Count TLS and readiness checks toward the grace
    # period, never infer completion from an idle socket or a successful probe.
    deadline = time.monotonic() + 15
    ingress()
    ready(root, changed, suffix, deadline)


def cleanup(root, changed):
    compose(root, 'rm', '-s', '-f', *[s + '-green' for s in changed])
    for service in changed:
        (PENDING / service).unlink()
    PENDING.rmdir()


def deploy(old):
    initial = (ROOT / 'versions/deploy.scope').read_text().strip() == 'edge-runtime'
    changed = list(PATHS) if initial else plan(old)
    verify(old)
    ingress()
    if not changed:
        sys.exit('No image change to deploy.')
    green = [s + '-green' for s in changed]
    if not initial:
        compose(ROOT, 'pull', *green, timeout=600)
    if not initial and 'backend' in changed:
        compose(ROOT, '--profile', 'release', 'run', '--rm', '--no-deps',
                '--entrypoint', 'python', 'migrate', '-m', 'app.core.migration_readiness')
    PENDING.mkdir()
    for service in changed:
        (PENDING / service).touch()
    try:
        start(ROOT, green)
        if initial:
            # The old ingress has no internal SSR listener. Only probe API until it switches.
            ready(ROOT, ['backend'], '-green')
        else:
            ready(ROOT, changed, '-green')
        PENDING.rename(ACTIVE)
        if initial:
            start(ROOT, ['caddy'])
        print('Green serving', *changed, flush=True)
        check_switch(ROOT, changed, '-green')
    except Exception:
        if ACTIVE.exists():
            if initial:
                start(old, ['caddy'])
            ACTIVE.rename(PENDING)
            ingress()
            time.sleep(15)
        cleanup(ROOT, changed)
        raise

    # No migration has run. The old digest can still be started on this database.
    try:
        if initial:
            # The legacy API owns jobs. Hand them off while green serves HTTP,
            # before waiting for five primary containers to become ready.
            compose(old, 'stop', '--timeout', '90', 'backend', OWNER)
            start(ROOT, [OWNER])
            subprocess.run(['bash', 'scripts/verify-background-owner.sh'], cwd=ROOT,
                           check=True, timeout=100)
        start(ROOT, changed)
        ready(ROOT, changed)
        if not initial and 'backend' in changed:
            start(ROOT, [OWNER])
        verify(ROOT)
        ACTIVE.rename(PENDING)
        print('Primary serving', *changed, flush=True)
        check_switch(ROOT, changed)
    except Exception:
        if PENDING.exists():
            PENDING.rename(ACTIVE)
        if initial:
            # Reverting also moves job ownership back into the API.
            # Keep green live until an operator can reconcile both roles.
            raise
        start(old, changed)
        if 'backend' in changed:
            start(old, [OWNER])
        ready(old, changed)
        verify(old)
        ACTIVE.rename(PENDING)
        ingress()
        time.sleep(15)
        cleanup(old, changed)
        raise
    link = APP / 'current.next'
    link.symlink_to(ROOT)
    link.replace(APP / 'current')
    cleanup(ROOT, changed)
    print('Release accepted', ROOT)


if __name__ == '__main__':
    try:
        deploy(Path(sys.argv[1]))
    except Exception:
        print('Release incomplete. Preserve routing and inspect both slots before recovery.', file=sys.stderr)
        raise
