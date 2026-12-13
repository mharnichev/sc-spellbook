"""Add only the API probe and a new Grafana dashboard to an accepted stack."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request

import deploy
import api_collect

HERE = Path(__file__).resolve().parent
ROOT = deploy.ROOT
DEST = ROOT / 'api-probe'


def install():
    if HERE != (deploy.APP / 'current/monitoring').resolve():
        raise RuntimeError('not active release')
    if any(deploy.APP.glob('*-required')) or (ROOT / 'deployment-required.json').exists():
        raise RuntimeError('recovery pending')
    if DEST.exists() or DEST.is_symlink() or not (ROOT / 'evidence/accepted.json').is_file():
        raise RuntimeError('unexpected monitoring state')
    before = deploy.application_state()
    client = deploy.Grafana('http://127.0.0.1:3300', (ROOT / 'secrets/grafana_admin_password').read_text().strip())
    client.verify()
    dashboard = json.loads((HERE / 'api-dashboard.json').read_text())
    if client.get('/api/search?dashboardUIDs=soulcuts-api'):
        raise RuntimeError('dashboard already exists')
    old = deploy.read_cron()
    if old.count(deploy.CRON_ENTRY) != 1 or 'api-probe' in old or not old.endswith('\n'):
        raise RuntimeError('unexpected cron state')
    cmd = '/usr/bin/python3 -I /opt/soulcuts/monitoring/api-probe/api_collect.py >/dev/null 2>&1'
    new = old + '* * * * * ' + cmd + '\n* * * * * /bin/sleep 30 && ' + cmd + '\n'
    if api_collect.publish():
        raise RuntimeError('probe failed')
    DEST.mkdir(mode=0o700)
    for path in ('api_collect.py', 'api_probe.py'):
        shutil.copyfile(HERE / path, DEST / path)
    if deploy.read_cron() != old or deploy.application_state() != before:
        raise RuntimeError('concurrent change')
    request = urllib.request.Request(client.url + '/api/dashboards/db',
        headers={'Authorization': client.authorization, 'Content-Type': 'application/json'},
        data=json.dumps({'dashboard': dashboard, 'overwrite': False}).encode())
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
        if json.load(response).get('uid') != 'soulcuts-api':
            raise RuntimeError('dashboard import failed')
    if deploy.read_cron() != old:
        raise RuntimeError('cron changed')
    subprocess.run(['crontab', '-'], text=True, input=new, check=True, timeout=10)
    if deploy.read_cron() != new or deploy.application_state() != before:
        raise RuntimeError('check installed state')
    print('API probe scheduled and dashboard created')


if __name__ == '__main__':
    os.umask(0o077)
    with deploy.release_lock():
        install()
