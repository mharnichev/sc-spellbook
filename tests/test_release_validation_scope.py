import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class ReleaseValidationScopeTests(unittest.TestCase):
    def test_only_app_digests_take_the_short_path(self):
        base = '1' * 40
        check = runpy.run_path(str(ROOT / 'scripts/validate-release-scope.py'))['release_only']
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ):
            root = Path(work)
            check.__globals__['ROOT'] = root
            for name in ('scripts/blue-green.py', 'scripts/verify-deployed-images.py',
                         'docker-compose.prod.yml', 'caddy/Caddyfile', 'versions/production.env'):
                (root / name).parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            scope = root / 'versions/deploy.scope'
            scope.write_text('blue-green\n')
            pins = root / 'versions/production.env'
            original = pins.read_text()
            candidate = '\n'.join(
                line.partition('@')[0] + '@sha256:' + '7' * 64 if line.startswith('SHOP_IMAGE=') else line
                for line in original.splitlines())
            pins.write_text(candidate)
            files = ['versions/production.env', 'versions/deploy.scope']

            def git(args, cwd):
                if args[1] == 'rev-parse':
                    return base.encode()
                if args[1] == 'diff':
                    return ('\0'.join(files) + '\0').encode()
                self.assertEqual(args[1], 'show')
                return (ROOT / args[2].split(':', 1)[1]).read_bytes()

            with patch('subprocess.check_output', side_effect=git):
                self.assertTrue(check(base))
                self.assertFalse(check(''))
                self.assertFalse(check('2' * 40))
                for drift in ('EXTRA=true', 'NUXT_PUBLIC_SEARCH_INDEXING_ENABLED=false'):
                    pins.write_text(candidate + '\n' + drift)
                    self.assertFalse(check(base))
                pins.write_text(candidate)
                files.append('caddy/Caddyfile')
                self.assertFalse(check(base))
                files.pop()
                scope.write_text('backend-only')
                self.assertFalse(check(base))
                scope.unlink()
                self.assertFalse(check(base))
