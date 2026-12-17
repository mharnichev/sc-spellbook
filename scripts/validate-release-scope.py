"""Use targeted Blue/Green checks only for app image updates on PRs and main."""
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PINS = 'versions/production.env'
SCOPE = 'versions/deploy.scope'


def release_only(base):
    if not re.fullmatch('[a-f0-9]{40}', base):
        return False

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=ROOT)

    if git('rev-parse', 'HEAD^1').decode().strip() != base:
        return False
    changes = set(git('diff', '--name-only', '-z', '--no-renames', base, 'HEAD').decode().split('\0')[:-1])
    if PINS not in changes or changes - {PINS, SCOPE}:
        return False
    if any(not (ROOT / path).is_file() or (ROOT / path).is_symlink() for path in changes):
        return False
    if (ROOT / SCOPE).read_text().strip() != 'blue-green':
        return False

    with tempfile.TemporaryDirectory() as directory:
        old = Path(directory)
        for path in (PINS, 'docker-compose.prod.yml', 'caddy/Caddyfile'):
            (old / path).parent.mkdir(exist_ok=True)
            (old / path).write_bytes(git('show', f'{base}:{path}'))
        os.environ['APP_DIR'] = directory
        rollout = runpy.run_path(str(ROOT / 'scripts/blue-green.py'))
        images = rollout['IMAGES']
        app_keys = {images['SERVICES'][service] for service in rollout['PATHS']}

        def stable_lines(root):
            lines = (root / PINS).read_text().splitlines()
            return [line.partition('@')[0] if line.partition('=')[0] in app_keys else line
                    for line in lines if not line.startswith('#')]

        if stable_lines(old) != stable_lines(ROOT):
            return False
        changed = rollout['plan'](old)
        print('Blue/Green candidates:', ', '.join(changed))
        return bool(changed)


if __name__ == '__main__':
    quick = release_only(os.environ.get('BASE_SHA', ''))
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print(f'release_only={str(quick).lower()}', file=output)
