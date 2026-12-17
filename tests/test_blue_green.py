import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class BlueGreenTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = Path(temp.name).resolve()
        self.old = self.app / 'old'
        self.new = self.app / 'new'
        for root in (self.old, self.new):
            for file in ('versions/production.env', 'caddy/Caddyfile', 'docker-compose.prod.yml'):
                (root / file).parent.mkdir(parents=True, exist_ok=True)
                (root / file).write_bytes((ROOT / file).read_bytes())
        (self.app / 'current').symlink_to(self.old)
        (self.app / 'routing').mkdir()
        (self.new / 'versions/deploy.scope').write_text('blue-green')
        self.pins = self.new / 'versions/production.env'
        self.pins.write_text('\n'.join(
            'SHOP_IMAGE=local/shop@sha256:' + '7' * 64 if line.startswith('SHOP_IMAGE=') else line
            for line in self.pins.read_text().splitlines()))
        env = patch.dict(os.environ, APP_DIR=str(self.app))
        env.start()
        self.addCleanup(env.stop)
        self.deploy = runpy.run_path(str(ROOT / 'scripts/blue-green.py'))['deploy']
        self.state = self.deploy.__globals__
        self.ready = self.state['ready']
        self.state.update(ROOT=self.new, verify=lambda *_: None, ready=lambda *_: None,
                          compose=lambda *_args, **_kwargs: None, ingress=lambda: None)

    def test_switch_overlaps_checks_but_final_probe_waits_for_drain(self):
        for ingress_time in (0, 4, 17):
            with self.subTest(ingress_time=ingress_time):
                clock = [0]
                probes = []

                def advance(seconds):
                    clock[0] += seconds

                self.state.update(ready=self.ready, ingress=lambda: advance(ingress_time),
                                  compose=lambda *a, **kw: probes.append(clock[0]))
                with patch('time.monotonic', lambda: clock[0]), patch('time.sleep', advance):
                    self.state['check_switch'](self.new, ['shop'], '-green')
                self.assertEqual(probes, [ingress_time, ingress_time + 1, max(15, ingress_time + 2)])

    @patch('time.sleep', return_value=None)
    def test_failed_green_ingress_restores_primary_before_cleanup(self, _sleep):
        routes = []

        def probe():
            routes.append(self.state['ACTIVE'].exists())
            if routes[-1]:
                raise RuntimeError('green ingress failed')

        self.state.update(ingress=probe, start=lambda *_: None)
        with self.assertRaisesRegex(RuntimeError, 'green ingress failed'):
            self.deploy(self.old)
        self.assertEqual(routes, [False, True, False])
        self.assertEqual((self.app / 'current').resolve(), self.old)
        self.assertEqual(list((self.app / 'routing').iterdir()), [])

    def test_infrastructure_and_settings_drift_refused_before_start(self):
        for file in (self.pins, self.new / 'caddy/Caddyfile', self.new / 'docker-compose.prod.yml'):
            original = file.read_text()
            file.write_text(original + '\nUNEXPECTED=true\n')
            with self.assertRaises(SystemExit):
                self.deploy(self.old)
            file.write_text(original)
            self.assertFalse(self.state['PENDING'].exists())

    @patch('time.sleep', return_value=None)
    def test_failure_during_primary_replacement_restores_old_before_switch(self, _sleep):
        starts = []

        def start(root, services):
            starts.append((root, services, self.state['ACTIVE'].exists()))
            if root == self.new and services == ['shop']:
                raise RuntimeError('primary failed')

        self.state.update(start=start)
        with self.assertRaisesRegex(RuntimeError, 'primary failed'):
            self.deploy(self.old)
        self.assertEqual(starts, [(self.new, ['shop-green'], False),
                                  (self.new, ['shop'], True), (self.old, ['shop'], True)])
        self.assertEqual((self.app / 'current').resolve(), self.old)
        self.assertEqual(list((self.app / 'routing').iterdir()), [])

    @patch('time.sleep', return_value=None)
    def test_interruption_keeps_routing_and_blocks_another_release(self, _sleep):
        import subprocess

        def start(_root, services):
            if services == ['shop']:
                raise KeyboardInterrupt

        self.state.update(start=start)
        with self.assertRaises(KeyboardInterrupt):
            self.deploy(self.old)
        self.assertTrue((self.state['ACTIVE'] / 'shop').is_file())
        result = subprocess.run(['bash', '-c', 'source scripts/release-lock.sh && acquire_release_lock'],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Incomplete blue/green', result.stderr)
