import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DOCKER_STUB = '''
import json, os, sys

def digest(value):
    import hashlib
    return hashlib.sha256(value.encode()).hexdigest()

args = sys.argv[1:]
with open(os.environ["DOCKER_CALLS"], "a") as out:
    out.write(json.dumps(args) + "\\n")
if args[-3:] == ['config', '--format', 'json']:
    print(json.dumps({'services': {'backend': {'environment': {'API_METRICS_PORT': os.getenv('TEST_METRICS')}}}}))
    sys.exit(0)
if os.environ.get('EXPECT_ADMIN_LITERAL') and ('pull' in args or 'up' in args):
    assert args[-1] == 'admin-app'
    assert os.environ.get('ADMIN_APP_IMAGE') == json.loads(os.environ['TEST_IMAGE_REFS'])['admin-app']
if os.environ.get('EXPECT_FRONTEND_LITERALS') and ('pull' in args or 'up' in args):
    assert args[-2:] == ['admin-app', 'shop']
    refs = json.loads(os.environ['TEST_IMAGE_REFS'])
    assert os.environ.get('ADMIN_APP_IMAGE') == refs['admin-app']
    assert os.environ.get('SHOP_IMAGE') == refs['shop']
if os.environ.get('EXPECT_BACKEND_ADMIN_SHOP_LITERALS') and ('pull' in args or 'up' in args):
    if 'pull' in args:
        assert args[-5:] == ['backend', 'booking-sms-reminders', 'migrate', 'admin-app', 'shop']
    else:
        assert args[-4:] == ['backend', 'booking-sms-reminders', 'admin-app', 'shop']
    refs = json.loads(os.environ['TEST_IMAGE_REFS'])
    assert os.environ.get('BACKEND_IMAGE') == refs['backend'] == refs['booking-sms-reminders']
    assert os.environ.get('ADMIN_APP_IMAGE') == refs['admin-app']
    assert os.environ.get('SHOP_IMAGE') == refs['shop']
if os.environ.get('EXPECT_PUBLIC_ADMIN_LITERALS') and ('pull' in args or 'up' in args):
    assert args[-2:] == ['public-site', 'admin-app']
    refs = json.loads(os.environ['TEST_IMAGE_REFS'])
    assert os.environ.get('PUBLIC_SITE_IMAGE') == refs['public-site']
    assert os.environ.get('ADMIN_APP_IMAGE') == refs['admin-app']
if os.environ.get('EXPECT_SHOP_INGRESS_LITERALS') and ('pull' in args or 'up' in args):
    assert args[-2:] == ['shop', 'caddy']
    refs = json.loads(os.environ['TEST_IMAGE_REFS'])
    assert os.environ.get('SHOP_IMAGE') == refs['shop']
    assert os.environ.get('CADDY_IMAGE') == refs['caddy']
if args[:1] == ['run'] and args[-1] == 'import os; print(os.geteuid())':
    print(os.geteuid()); sys.exit(0)
if args[:1] == ['run'] and args[-1] == '--runtime-store':
    sys.exit(1 if os.environ.get('FAIL_INCIDENT_FILES') else 0)
if args[:2] == ['image', 'inspect']:
    if os.environ.get('FAIL_IMAGE_LOOKUP'):
        print('PRIVATE_TEST_SENTINEL', file=sys.stderr); sys.exit(1)
    print('sha256:' + digest(args[-1])); sys.exit(0)
if args[:1] == ['inspect'] and any('com.docker.compose.service' in arg for arg in args):
    services = ['backend', 'booking-sms-reminders', 'shop', 'admin-app', 'public-site', 'blog', 'caddy', 'postgres']
    container_ids = {digest(name): name for name in services}
    service = container_ids[args[-1]]
    refs = json.loads(os.environ['TEST_IMAGE_REFS'])
    image_id = 'sha256:' + digest(refs[service])
    if os.environ.get('FAIL_IMAGE_SERVICE') == service:
        image_id = 'sha256:' + '0' * 64
    print(image_id + '|true|' + service + '|soulcuts'); sys.exit(0)
if "stop" in args and os.environ.get("DEPLOY_TEST"):
    open(os.environ["DOCKER_CALLS"] + ".stopped", "w").close()
if any("pg_dump" in arg for arg in args):
    if os.environ.get("FAIL_DUMP"):
        sys.exit(1)
    print("synthetic custom archive")
if "run" in args and args[-1] == "migrate" and os.environ.get("FAIL_MIGRATE"):
    sys.exit(1)
if "app.core.migration_readiness" in args and os.environ.get("FAIL_SCHEMA"):
    sys.exit(1)
if any("SELECT count(*) = 1 AND count(*) FILTER" in arg for arg in args):
    assert "exec" in args and "postgres" in args
    assert any("default_transaction_read_only=on" in arg for arg in args)
    if os.environ.get("FAIL_SOURCE_HEAD_QUERY"):
        sys.exit(1)
    print(os.environ.get("TEST_SOURCE_HEAD_MATCH", "t")); sys.exit(0)
if any("count(*) FROM pg_locks" in arg for arg in args) and os.environ.get("FAIL_LOCK"):
    sys.exit(1)
if any("Backend release preflight failed:" in arg for arg in args) and os.environ.get("FAIL_PREFLIGHT"):
    sys.exit(1)
if "--list" in args and os.environ.get("FAIL_LIST"):
    sys.exit(1)
if "ps" in args:
    if os.environ.get("FAIL_PS"):
        sys.exit(1)
    stopped = os.path.exists(os.environ["DOCKER_CALLS"] + ".stopped")
    print(digest(args[-1]) if "-q" in args else "" if stopped else os.environ.get("RUNNING_WRITERS", "backend\\nbooking-sms-reminders"))
if "inspect" in args:
    if any("RestartCount" in arg for arg in args):
        print("running 2026-10-19T00:00:00Z 0"); sys.exit(0)
    print("2026-10-19T00:00:00Z" if any("StartedAt" in arg for arg in args) else "unhealthy" if os.environ.get("FAIL_HEALTH") else "healthy")
if "logs" in args:
    print("background_workers state=failed role=owner code=worker_exited" if os.environ.get("FAIL_OWNER") else "background_workers state=running role=owner code=None")
if "up" in args and os.environ.get("FAIL_UP"):
    sys.exit(1)
if "pull" in args and os.environ.get("FAIL_PULL"):
    sys.exit(1)
if any("pg_restore --exit-on-error" in arg for arg in args) and os.environ.get("FAIL_RESTORE"):
    sys.exit(1)
'''


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve()
        self.release_root = ROOT
        self.env = {**os.environ, "APP_DIR": str(self.path), "BACKUP_DIR": str(self.path / "backups")}

    def run_script(self, name, *args):
        return subprocess.run(["bash", str(self.release_root / "scripts" / name), *map(str, args)],
                              env=self.env, capture_output=True, text=True)

    def stub_docker(self):
        binary = self.path / "bin"
        binary.mkdir()
        docker = binary / "docker"
        # The CLI stub runs hundreds of times and uses only the standard library.
        docker.write_text(f"#!{sys.executable} -S\n{DOCKER_STUB}")
        docker.chmod(0o755)
        self.calls = self.path / "calls.jsonl"
        self.env.update(PATH=f"{binary}:{os.environ['PATH']}", DOCKER_CALLS=str(self.calls))
        self.dump = self.path / "backup.dump"
        self.dump.write_bytes(b"synthetic archive")

    def operations(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_files_include_uploads_and_imports_with_private_permissions(self):
        for folder in ("uploads", "imports"):
            target = self.path / "data" / folder
            target.mkdir(parents=True)
            (target / "synthetic.txt").write_text(folder)
        result = self.run_script("backup-files.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        archive, = (self.path / "backups").glob("*.tar.gz")
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        with tarfile.open(archive) as data:
            self.assertIn("uploads/synthetic.txt", data.getnames())
            self.assertIn("imports/synthetic.txt", data.getnames())
            self.assertEqual(data.extractfile("imports/synthetic.txt").read(), b"imports")

    def test_files_allow_absent_imports(self):
        (self.path / "data/uploads").mkdir(parents=True)
        result = self.run_script("backup-files.sh")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_files_fail_when_uploads_missing(self):
        self.assertNotEqual(self.run_script("backup-files.sh").returncode, 0)

    def test_restore_requires_explicit_confirmation(self):
        self.stub_docker()
        self.assertNotEqual(self.run_script("restore-db.sh", self.dump).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_bad_archive_never_stops_writers_or_drops_database(self):
        self.stub_docker()
        self.env.update(CONFIRM_RESTORE="production", FAIL_LIST="1")
        self.assertNotEqual(self.run_script("restore-db.sh", self.dump).returncode, 0)
        self.assertEqual(len(self.operations()), 1)

    def test_restore_stops_all_writers_then_resumes_only_previous_services(self):
        self.stub_docker()
        self.env.update(CONFIRM_RESTORE="production")
        result = self.run_script("restore-db.sh", self.dump)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        stop = next(call for call in calls if "stop" in call)
        self.assertEqual(stop[-2:], ["backend", "booking-sms-reminders"])
        self.assertEqual(stop[stop.index('stop') + 1:stop.index('stop') + 3], ['--timeout', '90'])
        restore = next(call for call in calls if any("pg_restore --exit-on-error" in arg for arg in call))
        self.assertIn("--single-transaction", restore[-1])
        self.assertLess(calls.index(stop), calls.index(restore))
        self.assertEqual(calls[-1][-3:], ["start", "backend", "booking-sms-reminders"])

    def test_restore_does_not_start_dependencies_or_previously_stopped_writers(self):
        self.stub_docker()
        self.env.update(CONFIRM_RESTORE="production")
        for running in ("backend", "booking-sms-reminders", ""):
            with self.subTest(running=running):
                self.calls.write_text("")
                self.env["RUNNING_WRITERS"] = running
                result = self.run_script("restore-db.sh", self.dump)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.operations()
                self.assertFalse(any("up" in call for call in calls))
                starts = [call for call in calls if "start" in call]
                self.assertEqual(len(starts), int(bool(running)))
                if starts:
                    self.assertEqual(starts[0][-2:], ["start", running])

    def test_restore_failure_keeps_writers_stopped(self):
        self.stub_docker()
        self.env.update(CONFIRM_RESTORE="production", FAIL_RESTORE="1")
        result = self.run_script("restore-db.sh", self.dump)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("up" in call for call in self.operations()))
        self.assertIn("writers remain stopped", result.stderr)

    def test_failed_writer_inventory_never_drops_database(self):
        self.stub_docker()
        self.env.update(CONFIRM_RESTORE="production", FAIL_PS="1")
        self.assertNotEqual(self.run_script("restore-db.sh", self.dump).returncode, 0)
        self.assertFalse(any(any("dropdb" in arg for arg in call) for call in self.operations()))

    def prepare_deploy(self):
        self.stub_docker()
        self.release_root = self.path / 'candidate'
        shutil.copytree(ROOT / 'scripts', self.release_root / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        # Cutover system boundary: its private state/config/runtime behavior is exercised
        # by test_master_mono_dispatch_cutover; retain these deploy ordering/failure gates.
        (self.release_root / 'scripts/master-mono-dispatch-cutover.py').write_text('''import json,os,sys
from pathlib import Path
mode=sys.argv[1]
if mode=='schema-pair':
    print('0158_shop_alert_intents 0158_shop_alert_intents')
    raise SystemExit(0)
with open(os.environ['DOCKER_CALLS']+'.cutover','a') as stream: stream.write(mode+'\\n')
with open(os.environ['DOCKER_CALLS'],'a') as stream: stream.write(json.dumps(['cutover',mode])+'\\n')
if os.environ.get('FAIL_CUTOVER')==mode: raise SystemExit(1)
if mode=='resume-under-lock':
    Path(os.environ['DOCKER_CALLS']+'.resumed').touch()
if mode=='accepted' and os.environ.get('CUTOVER_RESUMED')!='1' and not Path(os.environ['DOCKER_CALLS']+'.resumed').exists():
    raise SystemExit(1)
''')
        (self.release_root / 'scripts/hold-release-lease.py').write_text(
            'import signal\nprint("CUTOVER_LEASE_PID=42 CUTOVER_LEASE_START_US=1770000000000000", flush=True)\nsignal.pause()\n')
        incident_store = self.path / 'data/sentry-incidents'
        incident_store.mkdir(parents=True, mode=0o700)
        preflight = self.release_root / 'scripts/check-sentry-incident-store.py'
        preflight.write_text(preflight.read_text().replace(
            "Path('/opt/soulcuts/data/sentry-incidents')", f'Path({str(incident_store)!r})'))
        shutil.copy2(ROOT / 'docker-compose.prod.yml', self.release_root / 'docker-compose.prod.yml')
        (self.release_root / 'versions').mkdir()
        pins = dict(line.split('=', 1) for line in (ROOT / 'versions/production.env').read_text().splitlines() if line and not line.startswith('#'))
        for key, digit in [('BACKEND_IMAGE', '1'), ('SHOP_IMAGE', '2'), ('ADMIN_APP_IMAGE', '3'), ('CADDY_IMAGE', '4'), ('POSTGRES_IMAGE', '5')]:
            pins[key] = 'local/' + key.lower() + '@sha256:' + digit * 64
        (self.release_root / 'versions/production.env').write_text('\n'.join(f'{key}={value}' for key, value in pins.items()) + '\n')
        refs = {name: pins[key] for name, key in [('backend', 'BACKEND_IMAGE'), ('booking-sms-reminders', 'BACKEND_IMAGE'),
                ('shop', 'SHOP_IMAGE'), ('admin-app', 'ADMIN_APP_IMAGE'), ('public-site', 'PUBLIC_SITE_IMAGE'),
                ('blog', 'BLOG_IMAGE'), ('caddy', 'CADDY_IMAGE'), ('postgres', 'POSTGRES_IMAGE')]}
        self.env['TEST_IMAGE_REFS'] = json.dumps(refs)
        (self.path / "env").mkdir()
        for name in ("caddy", "postgres", "backend", "public-site", "blog", "admin-app", "shop"):
            (self.path / "env" / f"{name}.env").write_text("# synthetic\n")
        previous = self.path / "previous"
        (previous / "versions").mkdir(parents=True)
        (previous / "versions/production.env").write_text("BACKEND_IMAGE=synthetic:previous\n")
        (self.path / "current").symlink_to(previous)
        self.previous = previous
        (self.path / "data/uploads").mkdir(parents=True)
        (self.path / "data/uploads/synthetic.txt").write_text("synthetic media")
        ip = self.path / "bin/ip"
        ip.write_text('#!/bin/sh\nprintf "[]"\n')
        ip.chmod(0o755)
        self.env["DEPLOY_TEST"] = "1"

    def test_backend_deploy_quiesces_writers_and_backs_up_files(self):
        self.prepare_deploy()
        result = self.run_script("deploy.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        stop = next(i for i, call in enumerate(calls) if "stop" in call)
        dump = next(i for i, call in enumerate(calls) if any("pg_dump" in arg for arg in call))
        up = next(i for i, call in enumerate(calls) if "up" in call)
        self.assertLess(stop, dump)
        self.assertEqual(calls[stop][calls[stop].index('stop') + 1:calls[stop].index('stop') + 3], ['--timeout', '90'])
        self.assertLess(dump, up)
        self.assertTrue(list((self.path / "backups").glob("pilot-*/*.tar.gz")))
        manifest, = (self.path / "backups").glob("pilot-*/manifest.json")
        self.assertEqual(len(json.loads(manifest.read_text())), 2)
        self.assertEqual((self.path / "current").resolve(), self.release_root)
        self.assertFalse((self.path / "backend-recovery-required").exists())
        self.assertFalse((self.path / "release.lock").exists())

    def test_cutover_order_and_failures_never_migrate_before_drain_or_accept_paused_pair(self):
        self.prepare_deploy()
        self.assertEqual(self.run_script('deploy.sh').returncode, 0)
        calls = self.operations()
        prepare = calls.index(['cutover', 'prepare'])
        stop = next(i for i, call in enumerate(calls) if 'stop' in call)
        pause = calls.index(['cutover', 'pause'])
        dump = next(i for i, call in enumerate(calls) if any('pg_dump' in arg for arg in call))
        up = next(i for i, call in enumerate(calls) if 'up' in call)
        paused = calls.index(['cutover', 'paused'])
        self.assertLess(prepare, stop); self.assertLess(stop, pause)
        self.assertLess(pause, dump); self.assertLess(up, paused)
        self.assertLess(paused, calls.index(['cutover', 'resume-under-lock']))
        self.assertLess(calls.index(['cutover', 'resume-under-lock']), calls.index(['cutover', 'accepted']))
        for phase in ('prepare', 'pause', 'paused'):
            with self.subTest(phase=phase):
                test = BackupRestoreTests(); test.setUp(); self.addCleanup(test.doCleanups)
                test.prepare_deploy(); test.env['FAIL_CUTOVER'] = phase
                self.assertNotIn(test.run_script('deploy.sh').returncode, (0, 3))
                operations = test.operations()
                if phase != 'paused':
                    self.assertFalse(any('up' in call or any('pg_dump' in arg for arg in call) for call in operations))
                self.assertEqual((test.path / 'backend-recovery-required').exists(), phase != 'prepare')
                self.assertEqual((test.path / 'current').resolve(), test.previous)

    def test_failed_cutover_acceptance_requests_refence_and_keeps_marker(self):
        for phase in ('resume-under-lock', 'accepted'):
            with self.subTest(phase=phase):
                case = BackupRestoreTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.prepare_deploy()
                case.env['FAIL_CUTOVER'] = phase
                self.assertNotEqual(case.run_script('deploy.sh').returncode, 0)
                self.assertIn(['cutover', 'refence'], case.operations())
                self.assertTrue((case.path / 'backend-recovery-required').exists())
                self.assertEqual((case.path / 'current').resolve(), case.previous)

    def test_missing_lease_never_stops_writers(self):
        self.prepare_deploy()
        (self.release_root / 'scripts/hold-release-lease.py').write_text(
            'import sys\nprint("LEASE_FAILURE=top_cache_lease_busy", file=sys.stderr)\nraise SystemExit(1)\n')
        result = self.run_script('deploy.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Paired database lease failure code: top_cache_lease_busy', result.stderr)
        self.assertIn('Could not acquire the paired database lease', result.stderr)
        self.assertFalse(any('stop' in call for call in self.operations()))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertFalse((self.path / 'release.lock').exists())

    def test_lease_failure_log_does_not_echo_untrusted_text(self):
        self.prepare_deploy()
        secret = 'postgres://operator:private-token@db.internal/barbershop_platform'
        (self.release_root / 'scripts/hold-release-lease.py').write_text(
            f'import sys\nprint({secret!r}, file=sys.stderr)\nraise SystemExit(1)\n')
        result = self.run_script('deploy.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(secret, result.stderr)
        self.assertIn('Could not acquire the paired database lease', result.stderr)
        self.assertFalse(any('stop' in call for call in self.operations()))

    def same_backend(self):
        (self.previous / 'versions/production.env').write_text((self.release_root / 'versions/production.env').read_text())

    def test_frontend_only_does_not_quiesce_backup_migrate_or_create_marker(self):
        self.prepare_deploy()
        self.same_backend()
        self.env['FAIL_MIGRATE'] = '1'
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertFalse(any('stop' in call or 'run' in call for call in calls))

        self.assertFalse(any(any('pg_dump' in arg for arg in call) for call in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertFalse((self.path / 'backups').exists())
        up, = [call for call in calls if 'up' in call]
        self.assertIn('--no-deps', up)
        self.assertNotIn('backend', up)
        self.assertNotIn('booking-sms-reminders', up)
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def test_frontend_only_failure_does_not_stop_writers_or_mark_backend_recovery(self):
        self.prepare_deploy()
        self.same_backend()
        self.env['FAIL_UP'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(any('stop' in call or 'run' in call for call in self.operations()))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertEqual((self.path / 'current').resolve(), self.previous.resolve())

    def test_edge_runtime_guards_and_service_boundaries(self):
        self.prepare_deploy()
        (self.release_root / 'versions/deploy.scope').write_text('edge-runtime\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        shutil.copy2(self.release_root / 'versions/production.env', self.previous / 'versions/production.env')
        self.env['TEST_METRICS'] = '9000'
        result = self.run_script('deploy.sh')
        self.assertIn('API_METRICS_PORT', result.stderr)
        self.assertFalse(any('up' in c for c in self.operations()))
        del self.env['TEST_METRICS']
        probe = self.release_root / 'scripts/blue-green.py'
        probe.write_text("import sys\nfrom pathlib import Path\nassert Path(sys.argv[1]) == Path(" +
                         repr(str(self.previous)) + ")\nprint('handoff to blue-green')\n")
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('handoff to blue-green', result.stdout)
        self.assertFalse(any('stop' in c or 'run' in c or 'up' in c for c in self.operations()))

    def prepare_admin_only(self):
        self.prepare_deploy()
        self.same_backend()
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('admin_app_image@sha256:' + '3' * 64,
                                                'admin_app_image@sha256:' + '6' * 64))
        shutil.copy2(self.release_root / 'docker-compose.prod.yml', self.previous / 'docker-compose.prod.yml')
        for root in (self.release_root, self.previous):
            (root / 'caddy').mkdir()
            (root / 'caddy/Caddyfile').write_text('synthetic identical caddy configuration')
        (self.release_root / 'versions/deploy.scope').write_text('admin-app\n')
        self.env['EXPECT_ADMIN_LITERAL'] = '1'

    def test_admin_only_never_pulls_or_recreates_other_services(self):
        self.prepare_admin_only()
        self.env['ADMIN_APP_IMAGE'] = 'untrusted-shell-override'
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([call[call.index('pull'):] for call in calls if 'pull' in call], [['pull', 'admin-app']])
        self.assertEqual([call[call.index('up'):] for call in calls if 'up' in call], [['up', '-d', '--no-deps', 'admin-app']])
        self.assertFalse(any('stop' in call or 'run' in call for call in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def prepare_backend_admin(self):
        self.prepare_admin_only()
        self.env.pop('EXPECT_ADMIN_LITERAL')
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('backend_image@sha256:' + '1' * 64,
                                                'backend_image@sha256:' + '7' * 64))
        (self.release_root / 'versions/deploy.scope').write_text('backend-admin\n')

    def prepare_backend_admin_shop(self):
        self.prepare_admin_shop()
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('backend_image@sha256:' + '1' * 64,
                                                'backend_image@sha256:' + '7' * 64))
        (self.release_root / 'versions/deploy.scope').write_text('backend-admin-shop\n')
        self.env['EXPECT_BACKEND_ADMIN_SHOP_LITERALS'] = '1'

    def prepare_public_admin(self):
        self.prepare_admin_only()
        self.env.pop('EXPECT_ADMIN_LITERAL')
        path = self.previous / 'versions/production.env'
        path.write_text('\n'.join('PUBLIC_SITE_IMAGE=local/public-site@sha256:' + '9' * 64
                                 if line.startswith('PUBLIC_SITE_IMAGE=') else line
                                 for line in path.read_text().splitlines()) + '\n')
        (self.release_root / 'versions/deploy.scope').write_text('public-admin\n')
        self.env['EXPECT_PUBLIC_ADMIN_LITERALS'] = '1'

    def test_public_only_scope(self):
        self.prepare_public_admin()
        self.env.pop('EXPECT_PUBLIC_ADMIN_LITERALS')
        (self.release_root / 'versions/deploy.scope').write_text('public-site\n')
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('admin_app_image@sha256:' + '6' * 64,
                                                'admin_app_image@sha256:' + '3' * 64))
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c], [['pull', 'public-site']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c], [['up', '-d', '--no-deps', 'public-site']])

    def test_public_only_rejects_admin_change(self):
        self.prepare_public_admin()
        (self.release_root / 'versions/deploy.scope').write_text('public-site\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_public_admin_only_pulls_and_updates_its_literal_images(self):
        self.prepare_public_admin()
        self.env.update(PUBLIC_SITE_IMAGE='untrusted-public', ADMIN_APP_IMAGE='untrusted-admin',
                        SHOP_IMAGE='untrusted-shop', BLOG_IMAGE='untrusted-blog')
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c], [['pull', 'public-site', 'admin-app']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c], [['up', '-d', '--no-deps', 'public-site', 'admin-app']])
        self.assertFalse(any('stop' in c or 'run' in c or any('pg_dump' in a for a in c) for c in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertFalse((self.path / 'backups').exists())
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def test_public_admin_rejects_other_pins_and_shared_configuration_before_docker(self):
        for mutation in ('BACKEND_IMAGE', 'SHOP_IMAGE', 'BLOG_IMAGE', 'CADDY_IMAGE',
                         'POSTGRES_IMAGE', 'duplicate-public', 'missing-public', 'compose', 'caddy', 'missing-caddy'):
            with self.subTest(mutation=mutation):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_public_admin()
                pins = test.release_root / 'versions/production.env'
                if mutation.endswith('_IMAGE'):
                    pins.write_text('\n'.join(line.split('@sha256:', 1)[0] + '@sha256:' + 'a' * 64 if line.startswith(mutation + '=') else line
                                              for line in pins.read_text().splitlines()) + '\n')
                elif mutation == 'duplicate-public':
                    pins.write_text(pins.read_text() + 'PUBLIC_SITE_IMAGE=invalid\n')
                elif mutation == 'missing-public':
                    pins.write_text('\n'.join(line for line in pins.read_text().splitlines()
                                              if not line.startswith('PUBLIC_SITE_IMAGE=')) + '\n')
                elif mutation == 'missing-caddy':
                    (test.previous / 'caddy/Caddyfile').unlink()
                else:
                    (test.previous / ('docker-compose.prod.yml' if mutation == 'compose' else 'caddy/Caddyfile')).write_text('changed')
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertFalse(test.calls.exists())

    def test_public_admin_retry_and_single_image_updates_stay_narrow(self):
        for mode in ('noop', 'admin-only', 'public-only'):
            with self.subTest(mode=mode):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_public_admin()
                old = test.previous / 'versions/production.env'
                new = dict(line.split('=', 1) for line in (test.release_root / 'versions/production.env').read_text().splitlines())
                unchanged = {'PUBLIC_SITE_IMAGE', 'ADMIN_APP_IMAGE'} if mode == 'noop' else {'PUBLIC_SITE_IMAGE' if mode == 'admin-only' else 'ADMIN_APP_IMAGE'}
                old.write_text('\n'.join(key + '=' + (new[key] if key in unchanged else value)
                                         for key, value in (line.split('=', 1) for line in old.read_text().splitlines())) + '\n')
                result = test.run_script('deploy.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([c[c.index('up'):] for c in test.operations() if 'up' in c],
                                 [['up', '-d', '--no-deps', 'public-site', 'admin-app']])
                self.assertFalse(any('run' in c or 'stop' in c for c in test.operations()))

    def test_public_admin_failure_keeps_current_without_writer_restart(self):
        for failure in ('FAIL_PULL', 'FAIL_SCHEMA', 'FAIL_UP', 'FAIL_HEALTH', 'FAIL_OWNER', 'FAIL_IMAGE_LOOKUP', 'FAIL_LOCK'):
            with self.subTest(failure=failure):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_public_admin()
                test.env[failure] = '1'
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertEqual((test.path / 'current').resolve(), test.previous)
                self.assertFalse(any('run' in c or 'stop' in c for c in test.operations()))
                self.assertFalse((test.path / 'backend-recovery-required').exists())

    def test_public_admin_rejects_mixed_scope_and_image_selectors(self):
        self.prepare_public_admin()
        script = self.release_root / 'scripts/admin-only-release.py'
        for flags in (('--public-admin', '--shop-image'), ('--public-admin', '--caddy-image'),
                      ('--public-image',), ('--public-admin', '--admin-shop'),
                      ('--public-admin', '--backend-admin'), ('--public-admin', '--shop-ingress'),
                      ('--public-admin', '--public-image', '--shop-image')):
            with self.subTest(flags=flags):
                result = subprocess.run(['python3', '-B', str(script), str(self.previous),
                                         str(self.release_root), *flags], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), '')
        self.assertFalse(self.calls.exists())

    def test_actual_schema_preflight_accepts_only_the_exact_reviewed_head(self):
        self.prepare_deploy()
        self.env['FAIL_PREFLIGHT'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        code = next(call[-2] for call in self.operations()
                    if any('Backend release preflight failed:' in arg for arg in call))
        harness = '''import sys, types
def module(name):
    value = types.ModuleType(name)
    value.__path__ = []
    sys.modules[name] = value
    if '.' in name:
        parent, child = name.rsplit('.', 1)
        setattr(sys.modules[parent], child, value)
    return value
for name in ('app', 'app.core', 'app.core.config', 'app.core.proxy_trust',
             'app.core.migration_readiness', 'app.core.background_workers',
             'app.core.shop_request_size', 'app.services', 'app.services.master_mono',
             'app.services.mono_checkbox_poll', 'app.services.shop_online_payment',
             'app.services.checkout_reminders', 'app.services.checkout_reminder_email',
             'app.services.checkout_reminder_smtp', 'app.utils',
             'app.utils.backfill_product_names_en', 'app.utils.backfill_category_names_en',
             'app.utils.backfill_shop_content_en', 'app.dependencies',
             'app.dependencies.shop_input', 'alembic', 'alembic.config', 'alembic.script'):
    module(name)
sys.modules['app.core.config'].Settings = lambda: None
sys.modules['alembic.config'].Config = lambda path: object()
sys.modules['alembic.script'].ScriptDirectory = types.SimpleNamespace(
    from_config=lambda config: types.SimpleNamespace(get_heads=lambda: HEADS))
'''
        for heads in (['0158_shop_alert_intents'], ['0153_order_owner_archive'], ['0151_master_mono_url_provenance'], ['0150_master_mono_expired_close'], ['0149_master_mono_opaque_route'], ['0148_master_mono_returned_url'], ['0147_pos_checkout_intents'], ['0144_master_rewards'], [],
                      ['0158_shop_alert_intents', 'other_branch'],
                      ['0148_unreviewed'], ['0158_shop_alert_intents'] * 2):
            with self.subTest(heads=heads):
                result = subprocess.run(['python3', '-B', '-c', 'HEADS=' + repr(heads) + '\n' + harness + '\n' + code, '0158_shop_alert_intents'],
                                        capture_output=True, text=True)
                expected = heads == ['0158_shop_alert_intents']
                self.assertEqual(result.returncode == 0, expected, result.stderr)
                if not expected:
                    self.assertIn('Backend release preflight failed:', result.stderr)
                    self.assertNotIn('Traceback', result.stderr)
        self.assertFalse(any('stop' in c or 'up' in c or ('run' in c and c[-1] == 'migrate')
                             for c in self.operations()))
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def prepare_admin_shop(self):
        self.prepare_admin_only()
        self.env.pop('EXPECT_ADMIN_LITERAL')
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('shop_image@sha256:' + '2' * 64,
                                                'shop_image@sha256:' + '8' * 64))
        (self.release_root / 'versions/deploy.scope').write_text('admin-shop\n')
        self.env['EXPECT_FRONTEND_LITERALS'] = '1'

    def test_admin_shop_updates_only_explicit_images_without_writers(self):
        self.prepare_admin_shop()
        self.env.update(ADMIN_APP_IMAGE='untrusted-admin', SHOP_IMAGE='untrusted-shop')
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c], [['pull', 'admin-app', 'shop']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c], [['up', '-d', '--no-deps', 'admin-app', 'shop']])
        self.assertFalse(any('stop' in c or 'run' in c for c in calls))
        self.assertEqual((self.path / 'current').resolve(), self.release_root)
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def test_admin_shop_allows_only_exact_shop_runtime_override_removal(self):
        token = '      NUXT_PUBLIC_DOBRODESK_ENABLED: "false"\n'
        for mutation in ('exact', 'unchanged-pins', 'other-scope', 'duplicate',
                         'true-literal', 'other-compose', 'other-service', 'caddy'):
            with self.subTest(mutation=mutation):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_admin_shop()
                old = test.previous / 'docker-compose.prod.yml'
                new = test.release_root / 'docker-compose.prod.yml'
                before, shop = old.read_text().split('\n  shop:\n', 1)
                old.write_text(before + '\n  shop:\n' + shop.replace(
                    '    environment:\n', '    environment:\n' + token, 1))
                if mutation == 'unchanged-pins':
                    shutil.copy2(test.release_root / 'versions/production.env',
                                 test.previous / 'versions/production.env')
                elif mutation == 'other-scope':
                    (test.release_root / 'versions/deploy.scope').write_text('admin-app\n')
                elif mutation == 'duplicate':
                    old.write_text(old.read_text().replace(token, token * 2))
                elif mutation == 'true-literal':
                    old.write_text(old.read_text().replace(token, token.replace('false', 'true')))
                elif mutation == 'other-compose':
                    new.write_text(new.read_text() + '# unrelated change\n')
                elif mutation == 'other-service':
                    old.write_text(old.read_text().replace(token, '').replace(
                        '\n  backend:\n', '\n  backend:\n' + token, 1))
                elif mutation == 'caddy':
                    (test.release_root / 'caddy/Caddyfile').write_text('changed')
                result = test.run_script('deploy.sh')
                if mutation in ('exact', 'unchanged-pins'):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(any('stop' in c or 'run' in c for c in test.operations()))
                    self.assertEqual([c[c.index('up'):] for c in test.operations() if 'up' in c],
                                     [['up', '-d', '--no-deps', 'admin-app', 'shop']])
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(test.calls.exists())

    def test_admin_shop_refuses_backend_other_pins_and_config_before_docker(self):
        for mutation in ('BACKEND_IMAGE', 'PUBLIC_SITE_IMAGE', 'BLOG_IMAGE', 'CADDY_IMAGE',
                         'POSTGRES_IMAGE', 'duplicate-shop', 'missing-pins', 'compose', 'caddy'):
            with self.subTest(mutation=mutation):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_admin_shop()
                pins = test.release_root / 'versions/production.env'
                if mutation.endswith('_IMAGE'):
                    pins.write_text('\n'.join(line+'-changed' if line.startswith(mutation+'=') else line for line in pins.read_text().splitlines())+'\n')
                elif mutation == 'duplicate-shop':
                    pins.write_text(pins.read_text()+'SHOP_IMAGE=invalid\n')
                elif mutation == 'missing-pins':
                    pins.unlink()
                else:
                    (test.previous / ('docker-compose.prod.yml' if mutation == 'compose' else 'caddy/Caddyfile')).write_text('changed')
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertFalse(test.calls.exists())

    def test_admin_shop_noop_and_single_app_retries_never_broaden_scope(self):
        for mode in ('noop', 'admin-only', 'shop-only'):
            with self.subTest(mode=mode):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_admin_shop()
                path = test.previous / 'versions/production.env'
                if mode in ('noop', 'admin-only'):
                    path.write_text(path.read_text().replace('shop_image@sha256:'+'8'*64, 'shop_image@sha256:'+'2'*64))
                if mode in ('noop', 'shop-only'):
                    path.write_text(path.read_text().replace('admin_app_image@sha256:'+'6'*64, 'admin_app_image@sha256:'+'3'*64))
                result = test.run_script('deploy.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any('run' in c or 'stop' in c for c in test.operations()))

    def test_admin_shop_failures_preserve_current_and_never_stop_backend(self):
        for failure in ('FAIL_PULL', 'FAIL_SCHEMA', 'FAIL_UP', 'FAIL_HEALTH', 'FAIL_OWNER', 'FAIL_IMAGE_LOOKUP'):
            with self.subTest(failure=failure):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_admin_shop()
                test.env[failure] = '1'
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertEqual((test.path / 'current').resolve(), test.previous)
                self.assertFalse(any('run' in c or 'stop' in c for c in test.operations()))

    def test_backend_shop_requires_exact_images_and_unchanged_shared_config(self):
        self.prepare_admin_shop()
        previous_pins = self.previous / 'versions/production.env'
        old = previous_pins.read_text()
        expected = old.replace('admin_app_image@sha256:' + '6' * 64,
                               'admin_app_image@sha256:' + '3' * 64)
        expected = expected.replace('backend_image@sha256:' + '1' * 64,
                                    'backend_image@sha256:' + '7' * 64)
        from runpy import run_path
        validate = run_path(str(self.release_root / 'scripts/admin-only-release.py'))['admin_image']
        previous_pins.write_text(expected)
        self.assertIn('shop_image@sha256:' + '2' * 64,
                      validate(self.previous, self.release_root, backend_shop=True, select_shop=True))
        previous_pins.write_text(old)
        self.assertFalse(validate(self.previous, self.release_root, backend_shop=True))
        previous_pins.write_text(expected)
        caddy = self.release_root / 'caddy/Caddyfile'
        caddy.write_text(caddy.read_text() + '# unexpected edit\n')
        self.assertFalse(validate(self.previous, self.release_root, backend_shop=True))

    def prepare_shop_ingress(self):
        self.prepare_admin_shop()
        self.env.pop('EXPECT_FRONTEND_LITERALS')
        pins = self.previous / 'versions/production.env'
        pins.write_text(pins.read_text().replace('admin_app_image@sha256:'+'6'*64, 'admin_app_image@sha256:'+'3'*64))
        before = '\t@shop_api path /api/v1/public/products\n'
        (self.previous / 'caddy/Caddyfile').write_text(before)
        (self.release_root / 'caddy/Caddyfile').write_text(before.rstrip('\n')+' /api/v1/public/shop-promotions/quote\n')
        (self.release_root / 'versions/deploy.scope').write_text('shop-ingress\n')
        self.env['EXPECT_SHOP_INGRESS_LITERALS'] = '1'

    def test_shop_ingress_only_replaces_shop_caddy_with_literal_pins(self):
        self.prepare_shop_ingress()
        self.env.update(SHOP_IMAGE='untrusted-shop', CADDY_IMAGE='untrusted-caddy')
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c], [['pull', 'shop', 'caddy']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c], [['up', '-d', '--no-deps', 'shop', 'caddy']])
        self.assertFalse(any('run' in c or 'stop' in c for c in calls))
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def test_shop_seo_replaces_only_shop_public_site_and_caddy(self):
        self.prepare_shop_ingress()
        self.env.pop('EXPECT_SHOP_INGRESS_LITERALS')
        old = self.previous / 'versions/production.env'
        old.write_text('\n'.join(key + '=' + ('local/site@sha256:' + '9' * 64 if key == 'PUBLIC_SITE_IMAGE' else value)
                                 for key, value in (line.split('=', 1) for line in old.read_text().splitlines())) + '\n')
        line = '\theader @shop_pages X-Robots-Tag "noindex, nofollow, noarchive"\n'
        before = '\theader @shop_pages Cache-Control "no-store, private"\n'
        (self.previous / 'caddy/Caddyfile').write_text(before + line)
        caddy = self.release_root / 'caddy/Caddyfile'
        caddy.write_text(before)
        (self.release_root / 'versions/deploy.scope').write_text('shop-seo\n')
        caddy.write_text(before + '# unrelated edit\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(self.calls.exists())
        caddy.write_text(before)
        pins = self.release_root / 'versions/production.env'
        expected = pins.read_text()
        pins.write_text('\n'.join('PUBLIC_SITE_IMAGE=local/site:latest' if line.startswith('PUBLIC_SITE_IMAGE=') else line
                                  for line in expected.splitlines()) + '\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(self.calls.exists())
        pins.write_text(expected)
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c], [['pull', 'public-site', 'shop', 'caddy']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c], [['up', '-d', '--no-deps', 'public-site', 'shop', 'caddy']])
        self.assertFalse(any('run' in c or 'stop' in c for c in calls))
        self.assertEqual((self.path / 'current').resolve(), self.release_root)
        self.calls.unlink()
        retry = self.run_script('deploy.sh')
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual([c[c.index('up'):] for c in self.operations() if 'up' in c],
                         [['up', '-d', '--no-deps', 'public-site', 'shop', 'caddy']])

    def test_balance_ingress_accepts_only_exact_method_and_path_block(self):
        self.prepare_shop_ingress()
        from runpy import run_path
        module = run_path(str(self.release_root / 'scripts/admin-only-release.py'))
        anchor = b'\tredir /shop /shop/ 308\n'
        before = b'\t@shop_api path /api/v1/public/products /api/v1/public/shop-promotions/quote\n' + anchor
        after = before.replace(anchor, module['BALANCE_INGRESS'] + anchor)
        (self.previous / 'caddy/Caddyfile').write_bytes(before)
        caddy = self.release_root / 'caddy/Caddyfile'
        validate = module['admin_image']
        caddy.write_bytes(after)
        self.assertTrue(validate(self.previous, self.release_root, shop_ingress=True))
        for bad in (after.replace(b'entries\n', b'entries/*\n'),
                    after.replace(b'method GET POST', b'method GET POST PUT'),
                    after + b'# unrelated edit\n'):
            with self.subTest(bad=bad):
                caddy.write_bytes(bad)
                self.assertFalse(validate(self.previous, self.release_root, shop_ingress=True))

    def test_shop_payment_csp_rejects_a_wildcard_or_unrelated_edit(self):
        self.prepare_shop_ingress()
        from runpy import run_path
        module = run_path(str(self.release_root / 'scripts/admin-only-release.py'))
        before = b'\theader @shop_pages Cache-Control "no-store, private"\n'
        after = before + module['SHOP_PAYMENT_CSP']
        (self.previous / 'caddy/Caddyfile').write_bytes(before)
        caddy = self.release_root / 'caddy/Caddyfile'
        for candidate, expected in ((after, True),
                                    (after.replace(b'pay.monobank.ua', b'*.monobank.ua'), False),
                                    (after + b'# unrelated change\n', False)):
            caddy.write_bytes(candidate)
            self.assertEqual(bool(module['admin_image'](self.previous, self.release_root, shop_ingress=True)), expected)

    def test_shop_ingress_rejects_other_pins_and_unrelated_ingress_changes_before_docker(self):
        mutations = ['BACKEND_IMAGE', 'ADMIN_APP_IMAGE', 'PUBLIC_SITE_IMAGE', 'BLOG_IMAGE', 'CADDY_IMAGE', 'POSTGRES_IMAGE',
                     'compose', 'extra-caddy', 'missing-quote', 'duplicate-quote', 'quote-in-comment', 'wildcard',
                     'insert-before-existing-wildcard', 'identical-wildcard-retry']
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                case = BackupRestoreTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.prepare_shop_ingress()
                pins = case.release_root / 'versions/production.env'
                caddy = case.release_root / 'caddy/Caddyfile'
                if mutation.endswith('_IMAGE'):
                    pins.write_text('\n'.join(mutation+'=local/changed@sha256:'+'9'*64 if line.startswith(mutation+'=') else line for line in pins.read_text().splitlines())+'\n')
                elif mutation == 'compose':
                    (case.release_root / 'docker-compose.prod.yml').write_text('changed')
                elif mutation == 'extra-caddy':
                    caddy.write_text(caddy.read_text()+'# unrelated change\n')
                elif mutation == 'missing-quote':
                    caddy.write_text((case.previous / 'caddy/Caddyfile').read_text())
                elif mutation == 'duplicate-quote':
                    caddy.write_text(caddy.read_text()+'# /api/v1/public/shop-promotions/quote\n')
                elif mutation == 'quote-in-comment':
                    caddy.write_text((case.previous / 'caddy/Caddyfile').read_text()+'# /api/v1/public/shop-promotions/quote\n')
                elif mutation in ('insert-before-existing-wildcard', 'identical-wildcard-retry'):
                    before = '\t@shop_api path /api/v1/public/*\n'
                    after = before.replace('/*', ' /api/v1/public/shop-promotions/quote/*')
                    (case.previous / 'caddy/Caddyfile').write_text(after if mutation == 'identical-wildcard-retry' else before)
                    caddy.write_text(after)
                else:
                    caddy.write_text(caddy.read_text().replace('/shop-promotions/quote', '/shop-promotions/*'))
                self.assertNotEqual(case.run_script('deploy.sh').returncode, 0)
                self.assertFalse(case.calls.exists())

    def test_shop_ingress_retry_stays_scoped_after_partial_or_complete_activation(self):
        for quote_already_present, same_image in ((True, False), (False, True), (True, True)):
            with self.subTest(quote=quote_already_present, same_image=same_image):
                case = BackupRestoreTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.prepare_shop_ingress()
                if quote_already_present:
                    shutil.copy2(case.release_root / 'caddy/Caddyfile', case.previous / 'caddy/Caddyfile')
                if same_image:
                    case.same_backend()
                result = case.run_script('deploy.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any('run' in c or 'stop' in c for c in case.operations()))

    def test_shop_ingress_failures_keep_pointer_and_never_stop_writers(self):
        for failure in ('FAIL_PULL', 'FAIL_SCHEMA', 'FAIL_UP', 'FAIL_HEALTH', 'FAIL_OWNER', 'FAIL_IMAGE_LOOKUP'):
            with self.subTest(failure=failure):
                case = BackupRestoreTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.prepare_shop_ingress()
                case.env[failure] = '1'
                self.assertNotEqual(case.run_script('deploy.sh').returncode, 0)
                self.assertEqual((case.path / 'current').resolve(), case.previous)
                self.assertFalse(any('run' in c or 'stop' in c for c in case.operations()))

    def test_backend_only_keeps_backup_without_touching_frontends(self):
        self.prepare_backend_admin()
        for root, sha in ((self.previous, 'a'), (self.release_root, 'b')):
            pins = root / 'versions/production.env'
            pins.write_text('# BE source: ' + sha * 40 + '\n' + pins.read_text())
        (self.release_root / 'versions/deploy.scope').write_text('backend-only\n')
        path = self.previous / 'versions/production.env'
        path.write_text(path.read_text().replace('admin_app_image@sha256:' + '6' * 64,
                                                'admin_app_image@sha256:' + '3' * 64))
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c],
                         [['pull', 'backend', 'booking-sms-reminders', 'migrate']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c],
                         [['up', '-d', '--no-deps', 'backend', 'booking-sms-reminders']])
        self.assertTrue(any(any('pg_dump' in arg for arg in c) for c in calls))
        self.assertEqual([c[c.index('run'):] for c in calls if 'run' in c and c[-1] == 'migrate'],
                         [['run', '--rm', '--no-deps', '-e', 'PGOPTIONS=-c default_transaction_read_only=on', 'migrate']])
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def test_backend_only_rejects_admin_change(self):
        self.prepare_backend_admin()
        (self.release_root / 'versions/deploy.scope').write_text('backend-only\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_backend_admin_keeps_backup_migration_and_acceptance_gates_scoped(self):
        self.prepare_backend_admin()
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([c[c.index('pull'):] for c in calls if 'pull' in c],
                         [['pull', 'backend', 'booking-sms-reminders', 'migrate', 'admin-app']])
        self.assertEqual([c[c.index('up'):] for c in calls if 'up' in c],
                         [['up', '-d', '--no-deps', 'backend', 'booking-sms-reminders', 'admin-app']])
        self.assertTrue(any(any('pg_dump' in arg for arg in c) for c in calls))
        self.assertTrue(any(c[-1] == 'migrate' for c in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def test_backend_admin_rejects_unrelated_pins_config_and_missing_inputs_before_docker(self):
        for mutation in ('shop', 'backend-unchanged', 'compose', 'caddy', 'missing-pins'):
            with self.subTest(mutation=mutation):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_backend_admin()
                path = test.previous / 'versions/production.env'
                if mutation == 'shop':
                    path.write_text(path.read_text().replace('shop_image@sha256:' + '2' * 64,
                                                            'shop_image@sha256:' + '8' * 64))
                elif mutation == 'backend-unchanged':
                    path.write_text(path.read_text().replace('backend_image@sha256:' + '7' * 64,
                                                            'backend_image@sha256:' + '1' * 64))
                elif mutation == 'missing-pins':
                    path.unlink()
                else:
                    path = test.previous / ('docker-compose.prod.yml' if mutation == 'compose' else 'caddy/Caddyfile')
                    path.write_text('changed')
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertFalse(test.calls.exists())

    def test_backend_admin_failures_preserve_current_and_never_broaden_scope(self):
        for failure in ('FAIL_PULL', 'FAIL_PREFLIGHT', 'FAIL_DUMP', 'FAIL_MIGRATE', 'FAIL_SCHEMA',
                        'FAIL_UP', 'FAIL_HEALTH', 'FAIL_OWNER', 'FAIL_IMAGE_LOOKUP'):
            with self.subTest(failure=failure):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_backend_admin()
                test.env[failure] = '1'
                result = test.run_script('deploy.sh')
                self.assertNotIn(result.returncode, (0, 3))
                self.assertEqual((test.path / 'current').resolve(), test.previous)
                for call in test.operations():
                    if 'pull' in call or 'up' in call:
                        self.assertNotIn('--remove-orphans', call)
                        self.assertFalse(set(call) & {'shop', 'public-site', 'blog', 'caddy', 'postgres'})

    def test_backend_admin_shop_pulls_and_updates_exact_services(self):
        self.prepare_backend_admin_shop()
        self.env.update(BACKEND_IMAGE='untrusted-backend', ADMIN_APP_IMAGE='untrusted-admin',
                        SHOP_IMAGE='untrusted-shop')
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([call[call.index('pull'):] for call in calls if 'pull' in call],
                         [['pull', 'backend', 'booking-sms-reminders', 'migrate', 'admin-app', 'shop']])
        self.assertEqual([call[call.index('up'):] for call in calls if 'up' in call],
                         [['up', '-d', '--no-deps', 'backend', 'booking-sms-reminders', 'admin-app', 'shop']])
        self.assertTrue(any(any('pg_dump' in arg for arg in call) for call in calls))
        self.assertTrue(any(call[-1] == 'migrate' for call in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertEqual((self.path / 'current').resolve(), self.release_root)

    def test_backend_admin_shop_same_release_retry_only_redeploys_admin_and_shop(self):
        self.prepare_backend_admin_shop()
        self.env.pop('EXPECT_BACKEND_ADMIN_SHOP_LITERALS')
        current = self.path / 'current'
        current.unlink()
        current.symlink_to(self.release_root)
        self.env.update(ADMIN_APP_IMAGE='untrusted-admin', SHOP_IMAGE='untrusted-shop')
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertEqual([call[call.index('pull'):] for call in calls if 'pull' in call],
                         [['pull', 'admin-app', 'shop']])
        self.assertEqual([call[call.index('up'):] for call in calls if 'up' in call],
                         [['up', '-d', '--no-deps', 'admin-app', 'shop']])
        self.assertTrue(any('app.core.migration_readiness' in call for call in calls))
        self.assertFalse(any('stop' in call or 'run' in call or any('pg_dump' in arg for arg in call)
                             for call in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertEqual(current.resolve(), self.release_root)

    def test_backend_admin_shop_requires_all_three_pins_and_unchanged_shared_configuration(self):
        self.prepare_backend_admin_shop()
        from runpy import run_path
        module = run_path(str(self.release_root / 'scripts/admin-only-release.py'))
        validate = module['admin_image']
        new = module['images'].pins(self.release_root / 'versions/production.env')
        previous_pins = self.previous / 'versions/production.env'
        old = previous_pins.read_text()
        self.assertEqual(validate(self.previous, self.release_root, backend_admin_shop=True),
                         new['ADMIN_APP_IMAGE'])
        self.assertEqual(validate(self.previous, self.release_root, backend_admin_shop=True, select_shop=True),
                         new['SHOP_IMAGE'])
        previous_pins.write_text('\n'.join(f'{key}={value}' for key, value in new.items()) + '\n')
        self.assertFalse(validate(self.previous, self.release_root, backend_admin_shop=True))
        self.assertEqual(validate(self.previous, self.release_root, backend_admin_shop=True, allow_unchanged=True),
                         new['ADMIN_APP_IMAGE'])
        self.assertEqual(validate(self.previous, self.release_root, backend_admin_shop=True,
                                  allow_unchanged=True, select_shop=True), new['SHOP_IMAGE'])
        previous_pins.write_text(old)

        for key in ('BACKEND_IMAGE', 'ADMIN_APP_IMAGE', 'SHOP_IMAGE'):
            previous_pins.write_text('\n'.join(
                f'{key}={new[key]}' if line.startswith(key + '=') else line
                for line in old.splitlines()) + '\n')
            with self.subTest(pin=key):
                self.assertFalse(validate(self.previous, self.release_root, backend_admin_shop=True))
                self.assertFalse(validate(self.previous, self.release_root, backend_admin_shop=True,
                                          allow_unchanged=True))
        previous_pins.write_text('\n'.join(
            'BLOG_IMAGE=local/blog:unexpected' if line.startswith('BLOG_IMAGE=') else line
            for line in old.splitlines()) + '\n')
        self.assertFalse(validate(self.previous, self.release_root, backend_admin_shop=True))
        previous_pins.write_text(old)

        for name in ('docker-compose.prod.yml', 'caddy/Caddyfile'):
            candidate = self.release_root / name
            original = candidate.read_bytes()
            candidate.write_bytes(original + b'\n# unexpected edit\n')
            with self.subTest(configuration=name):
                self.assertFalse(validate(self.previous, self.release_root, backend_admin_shop=True))
            candidate.write_bytes(original)

    def test_backend_admin_shop_refuses_misaligned_inputs_before_docker(self):
        for mutation in ('BACKEND_IMAGE', 'ADMIN_APP_IMAGE', 'SHOP_IMAGE', 'BLOG_IMAGE',
                         'compose', 'caddy', 'missing-pins'):
            with self.subTest(mutation=mutation):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_backend_admin_shop()
                pins = test.release_root / 'versions/production.env'
                new = dict(line.split('=', 1) for line in pins.read_text().splitlines())
                previous_pins = test.previous / 'versions/production.env'
                if mutation in ('BACKEND_IMAGE', 'ADMIN_APP_IMAGE', 'SHOP_IMAGE'):
                    previous_pins.write_text('\n'.join(
                        f'{mutation}={new[mutation]}' if line.startswith(mutation + '=') else line
                        for line in previous_pins.read_text().splitlines()) + '\n')
                elif mutation == 'BLOG_IMAGE':
                    previous_pins.write_text('\n'.join(
                        'BLOG_IMAGE=local/blog:unexpected' if line.startswith('BLOG_IMAGE=') else line
                        for line in previous_pins.read_text().splitlines()) + '\n')
                elif mutation == 'missing-pins':
                    previous_pins.unlink()
                else:
                    name = 'docker-compose.prod.yml' if mutation == 'compose' else 'caddy/Caddyfile'
                    (test.previous / name).write_text('unexpected change')
                self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                self.assertFalse(test.calls.exists())

    def test_backend_admin_shop_failures_preserve_current_and_never_broaden_scope(self):
        for failure in ('FAIL_PULL', 'FAIL_UP', 'FAIL_HEALTH'):
            with self.subTest(failure=failure):
                test = BackupRestoreTests()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_backend_admin_shop()
                test.env[failure] = '1'
                result = test.run_script('deploy.sh')
                self.assertNotIn(result.returncode, (0, 3))
                self.assertEqual((test.path / 'current').resolve(), test.previous)
                for call in test.operations():
                    if 'pull' in call or 'up' in call:
                        self.assertNotIn('--remove-orphans', call)
                        self.assertFalse(set(call) & {'public-site', 'blog', 'caddy', 'postgres'})

    def test_admin_only_failure_keeps_current_and_other_services(self):
        self.prepare_admin_only()
        self.env['FAIL_UP'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertEqual((self.path / 'current').resolve(), self.previous.resolve())
        self.assertEqual([call[call.index('up'):] for call in self.operations() if 'up' in call], [['up', '-d', '--no-deps', 'admin-app']])
        self.assertFalse(any('stop' in call for call in self.operations()))

    def test_changed_shared_configuration_refuses_admin_only_path(self):
        for name in ('docker-compose.prod.yml', 'caddy/Caddyfile'):
            with self.subTest(name=name):
                # Separate synthetic releases avoid shared test state.
                test = BackupRestoreTests('runTest')
                test.setUp()
                try:
                    test.prepare_admin_only()
                    path = test.previous / name
                    path.write_text(path.read_text() + '\nchanged')
                    result = test.run_script('deploy.sh')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Required scope refused', result.stderr)
                    self.assertFalse(test.calls.exists())
                finally:
                    test.doCleanups()

    def test_required_admin_only_rejects_other_pins_and_missing_inputs_before_docker(self):
        for change in ('BACKEND_IMAGE', 'SHOP_IMAGE', 'PUBLIC_SITE_IMAGE', 'missing-caddy', 'duplicate-admin'):
            with self.subTest(change=change):
                test = BackupRestoreTests('runTest')
                test.setUp()
                try:
                    test.prepare_admin_only()
                    path = test.release_root / 'versions/production.env'
                    if change == 'missing-caddy':
                        (test.previous / 'caddy/Caddyfile').unlink()
                    elif change == 'duplicate-admin':
                        path.write_text(path.read_text() + 'ADMIN_APP_IMAGE=invalid\n')
                    else:
                        path.write_text('\n'.join(line+'-different' if line.startswith(change+'=') else line for line in path.read_text().splitlines())+'\n')
                    self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                    self.assertFalse(test.calls.exists())
                    self.assertEqual((test.path / 'current').resolve(), test.previous.resolve())
                finally:
                    test.doCleanups()

    def test_required_admin_only_acceptance_failures_never_broaden_scope(self):
        for flag in ('FAIL_PULL', 'FAIL_SCHEMA', 'FAIL_HEALTH', 'FAIL_OWNER', 'FAIL_IMAGE_SERVICE'):
            with self.subTest(flag=flag):
                test = BackupRestoreTests('runTest')
                test.setUp()
                try:
                    test.prepare_admin_only()
                    test.env[flag] = 'admin-app' if flag == 'FAIL_IMAGE_SERVICE' else '1'
                    self.assertNotEqual(test.run_script('deploy.sh').returncode, 0)
                    self.assertEqual((test.path / 'current').resolve(), test.previous.resolve())
                    calls = test.operations()
                    self.assertFalse(any('stop' in call or 'run' in call for call in calls))
                    self.assertTrue(all(call[-1]=='admin-app' for call in calls if 'up' in call or 'pull' in call))
                finally:
                    test.doCleanups()

    def test_required_admin_only_noop_rerun_stays_scoped(self):
        self.prepare_admin_only()
        self.same_backend()
        result = self.run_script('deploy.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call[call.index('up'):] for call in self.operations() if 'up' in call], [['up', '-d', '--no-deps', 'admin-app']])

    def test_existing_release_is_required(self):
        self.prepare_deploy()
        (self.path / 'current').unlink()
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_identical_backend_frontend_rollback_never_restarts_backend(self):
        self.prepare_deploy()
        self.same_backend()
        (self.previous / 'scripts').mkdir()
        for name in ('verify-background-owner.sh', 'verify-background-owner.py'):
            shutil.copy2(ROOT / 'scripts' / name, self.previous / 'scripts' / name)
        result = self.run_script('rollback.sh', self.release_root)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.operations()
        self.assertFalse(any('stop' in call or 'run' in call for call in calls))
        up, = [call for call in calls if 'up' in call]
        self.assertNotIn('backend', up)
        self.assertNotIn('booking-sms-reminders', up)
        self.assertIn('--no-deps', up)

    def test_backend_changing_rollback_refused_before_docker(self):
        self.prepare_deploy()
        self.assertNotEqual(self.run_script('rollback.sh', self.release_root).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_missing_or_failed_owner_never_clears_marker(self):
        self.prepare_deploy()
        self.env['FAIL_OWNER'] = '1'
        result = self.run_script('deploy.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.path / 'backend-recovery-required').exists())
        self.env.update(PILOT_MANUAL_GATE='verified', EXPECTED_RELEASE=str(self.release_root))
        self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode, 0)
        self.assertTrue((self.path / 'backend-recovery-required').exists())

    def test_acceptance_requires_exact_release(self):
        self.prepare_deploy()
        (self.path / 'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        for release in ('', '/wrong/release'):
            self.env['EXPECTED_RELEASE'] = release
            self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode, 0)
            self.assertTrue((self.path / 'backend-recovery-required').exists())

    def test_schema_mismatch_blocks_acceptance_after_resume(self):
        self.prepare_deploy()
        marker = self.path / 'backend-recovery-required'
        marker.write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        self.env.update(EXPECTED_RELEASE=str(self.release_root), CUTOVER_RESUMED='1', FAIL_SCHEMA='1')
        result = self.run_script('accept-shop-pilot.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(marker.exists())
        self.assertEqual((self.path / 'current').resolve(), self.previous.resolve())
        self.assertIn(['cutover', 'refence'], self.operations())
        self.assertNotIn(['cutover', 'accepted'], self.operations())

    def test_absent_owner_lock_blocks_acceptance(self):
        self.prepare_deploy()
        (self.path / 'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        self.env.update(PILOT_MANUAL_GATE='verified', EXPECTED_RELEASE=str(self.release_root), FAIL_LOCK='1')
        self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode, 0)
        self.assertTrue((self.path / 'backend-recovery-required').exists())

    def test_pending_master_qr_activation_blocks_acceptance_before_docker(self):
        self.prepare_deploy()
        (self.path/'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        (self.path/'master-qr-activation-required').write_text('private activation marker')
        self.env.update(PILOT_MANUAL_GATE='verified',EXPECTED_RELEASE=str(self.release_root))
        result=self.run_script('accept-shop-pilot.sh')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(self.calls.exists())
        self.assertTrue((self.path/'backend-recovery-required').exists())
        self.assertTrue((self.path/'master-qr-activation-required').exists())

    def test_acceptance_refuses_failed_phase_without_docker_queries(self):
        self.prepare_deploy()
        (self.path / 'backend-recovery-required').write_text(f'release={self.release_root}\nbackup=/missing\n')
        self.env.update(PILOT_MANUAL_GATE='verified', EXPECTED_RELEASE=str(self.release_root))
        self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertTrue((self.path / 'backend-recovery-required').exists())

    def test_pending_or_dangling_english_fence_blocks_acceptance(self):
        self.prepare_deploy()
        (self.path/'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        self.env.update(PILOT_MANUAL_GATE='verified', EXPECTED_RELEASE=str(self.release_root))
        marker = self.path/'english-backfill-required'
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                if symlink:
                    marker.symlink_to(self.path/'missing-private-target')
                else:
                    marker.write_text('private recovery state')
                self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode, 0)
                self.assertFalse(self.calls.exists())
                self.assertTrue((self.path/'backend-recovery-required').exists())
                self.assertEqual((self.path/'current').resolve(), self.previous.resolve())
                marker.unlink()

    def test_wrong_deployed_image_or_lookup_failure_never_accepts_or_leaks_errors(self):
        self.prepare_deploy()
        (self.path / 'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        self.env.update(PILOT_MANUAL_GATE='verified', EXPECTED_RELEASE=str(self.release_root))
        for key, value in [('FAIL_IMAGE_SERVICE', 'blog'), ('FAIL_IMAGE_LOOKUP', '1')]:
            with self.subTest(key=key):
                self.env[key] = value
                result = self.run_script('accept-shop-pilot.sh')
                self.env.pop(key)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('PRIVATE_TEST_SENTINEL', result.stdout + result.stderr)
                self.assertTrue((self.path / 'backend-recovery-required').exists())
                self.assertEqual((self.path / 'current').resolve(), self.previous.resolve())

    def test_pending_or_dangling_shop_online_fence_blocks_acceptance(self):
        self.prepare_deploy()
        (self.path/'backend-recovery-required').write_text(f'release={self.release_root}\nphase=pending_acceptance\n')
        self.env.update(PILOT_MANUAL_GATE='verified',EXPECTED_RELEASE=str(self.release_root))
        marker=self.path/'shop-online-activation-required'
        for symlink in (False,True):
            with self.subTest(symlink=symlink):
                if symlink:
                    marker.symlink_to(self.path/'missing-private-target')
                else:
                    marker.write_text('private recovery state')
                self.assertNotEqual(self.run_script('accept-shop-pilot.sh').returncode,0)
                self.assertFalse(self.calls.exists())
                self.assertTrue((self.path/'backend-recovery-required').exists())
                self.assertEqual((self.path/'current').resolve(),self.previous.resolve())
                marker.unlink()

    def test_frontend_image_mismatch_leaves_current_and_writers_untouched(self):
        self.prepare_deploy()
        self.same_backend()
        self.env['FAIL_IMAGE_SERVICE'] = 'admin-app'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertEqual((self.path / 'current').resolve(), self.previous.resolve())
        self.assertFalse((self.path / 'backend-recovery-required').exists())
        self.assertFalse(any('stop' in call for call in self.operations()))

    def test_old_image_fails_preflight_before_stopping_writers(self):
        self.prepare_deploy()
        self.env['FAIL_PREFLIGHT'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(any('stop' in call or 'up' in call for call in self.operations()))
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def test_live_source_head_refusal_leaves_marker_and_writers_untouched(self):
        for result, query_fails in (("f", False), ("", False), ("t\nf", False), ("t", True)):
            with self.subTest(result=result, query_fails=query_fails):
                test = type(self)()
                test.setUp()
                self.addCleanup(test.doCleanups)
                test.prepare_deploy()
                test.env["TEST_SOURCE_HEAD_MATCH"] = result
                if query_fails:
                    test.env["FAIL_SOURCE_HEAD_QUERY"] = "1"
                self.assertNotEqual(test.run_script("deploy.sh").returncode, 0)
                self.assertFalse((test.path / "backend-recovery-required").exists())
                self.assertFalse(any("stop" in call or "up" in call or (
                    "run" in call and call[-1] == "migrate" and "--entrypoint" not in call
                ) for call in test.operations()))

    def test_unsafe_incident_store_aborts_before_writers_or_migrations(self):
        self.prepare_deploy()
        store = self.path / 'data/sentry-incidents'
        store.chmod(0o755)
        result = self.run_script('deploy.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Sentry incident store preflight failed', result.stderr)
        self.assertFalse(any('stop' in call or 'up' in call for call in self.operations()))
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def test_runtime_incident_file_failure_aborts_before_writers_or_migrations(self):
        self.prepare_deploy()
        self.env['FAIL_INCIDENT_FILES'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        calls = self.operations()
        self.assertTrue(any('--runtime-store' in call for call in calls))
        self.assertFalse(any('stop' in call or 'up' in call or 'migrate' in call for call in calls))
        self.assertFalse((self.path / 'backend-recovery-required').exists())

    def test_actual_preflight_sanitizes_settings_import_validation_failure(self):
        self.prepare_deploy()
        self.env['FAIL_PREFLIGHT'] = '1'
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        call = next(call for call in self.operations() if any('Backend release preflight failed:' in arg for arg in call))
        code = call[-2]
        self.assertIn('from app.core.config import Settings', code)
        self.assertIn('Settings()', code)
        self.assertIn('import app.services.master_mono', code)
        self.assertIn('import app.services.mono_checkbox_poll', code)
        self.assertIn('[sys.argv[1]]', code)
        self.assertEqual(call[-1], '0158_shop_alert_intents')
        self.assertIn('import app.dependencies.shop_input', code)
        self.assertIn('import app.core.shop_request_size', code)
        for module in ('checkout_reminders', 'checkout_reminder_email', 'checkout_reminder_smtp'):
            self.assertIn('import app.services.' + module, code)
        self.assertIn('import app.utils.backfill_shop_content_en', code)
        self.assertIn('import app.services.shop_online_payment', code)
        self.assertIn('import app.utils.backfill_product_names_en', code)
        self.assertIn('import app.utils.backfill_category_names_en', code)
        harness = '''import builtins
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name == 'app.core.config':
        raise ValueError('PRIVATE_SYNTHETIC_VALIDATION_INPUT')
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
'''
        result = subprocess.run(['python3', '-B', '-c', harness + '\n' + code, '0158_shop_alert_intents'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Backend release preflight failed:', result.stderr)
        self.assertNotIn('PRIVATE_SYNTHETIC_VALIDATION_INPUT', result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_mutable_engine_pin_is_rejected_before_pull_or_writer_stop(self):
        self.prepare_deploy()
        path = self.release_root / 'versions/production.env'
        data = path.read_text()
        data = '\n'.join('POSTGRES_IMAGE=postgres:16-alpine' if line.startswith('POSTGRES_IMAGE=') else line
                         for line in data.splitlines())
        path.write_text(data + '\n')
        self.assertNotEqual(self.run_script('deploy.sh').returncode, 0)
        self.assertFalse(any('pull' in call or 'stop' in call or 'up' in call for call in self.operations()))

    def test_backend_deploy_failure_never_automatically_starts_old_code(self):
        self.prepare_deploy()
        self.env["FAIL_UP"] = "1"
        result = self.run_script("deploy.sh")
        self.assertNotEqual(result.returncode, 0)
        calls = self.operations()
        self.assertEqual(sum("up" in call for call in calls), 1)
        self.assertEqual(calls[-1][-5:], ["stop", "--timeout", "90", "backend", "booking-sms-reminders"])
        self.assertEqual((self.path / "current").resolve(), self.previous.resolve())
        self.assertIn("Refusing automatic image rollback", result.stderr)

    def test_failed_backup_or_migration_keeps_writers_stopped(self):
        self.prepare_deploy()
        for failure in ("FAIL_DUMP", "FAIL_LIST", "FAIL_MIGRATE", "FAIL_SCHEMA"):
            with self.subTest(failure=failure):
                self.calls.write_text("")
                (self.path / "backend-recovery-required").unlink(missing_ok=True)
                self.env[failure] = "1"
                result = self.run_script("deploy.sh")
                self.env.pop(failure)
                self.assertNotEqual(result.returncode, 0)
                calls = self.operations()
                self.assertFalse(any("up" in call for call in calls))
                self.assertTrue((self.path / "backend-recovery-required").exists())
                self.assertEqual((self.path / "current").resolve(), self.previous.resolve())

    def test_mutex_rejects_deploy_before_docker(self):
        self.prepare_deploy()
        (self.path / "release.lock").mkdir()
        result = self.run_script("deploy.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_failed_backend_health_blocks_a_later_deploy_even_if_pull_would_fail(self):
        self.prepare_deploy()
        self.env["FAIL_HEALTH"] = "1"
        result = self.run_script("deploy.sh")
        self.assertNotEqual(result.returncode, 0)
        marker = self.path / "backend-recovery-required"
        self.assertTrue(marker.exists())
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        before = self.operations()
        self.env.pop("FAIL_HEALTH")
        self.env["FAIL_PULL"] = "1"
        retry = self.run_script("deploy.sh")
        self.assertNotEqual(retry.returncode, 0)
        self.assertIn("Backend recovery is required", retry.stderr)
        self.assertEqual(self.operations(), before)
        self.assertEqual((self.path / "current").resolve(), self.previous.resolve())


if __name__ == "__main__":
    unittest.main()
