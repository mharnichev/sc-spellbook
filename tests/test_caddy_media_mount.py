import runpy
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = runpy.run_path(str(ROOT / "scripts/validate-caddy-media-mount.py"))


class CaddyMediaMountTests(unittest.TestCase):
    def test_only_the_readonly_media_mount_is_allowed(self):
        candidate = (ROOT / "docker-compose.prod.yml").read_text()
        mount = VALIDATOR["MOUNT"]
        previous = candidate.replace(mount, "")
        self.assertTrue(VALIDATOR["valid"](previous, candidate))
        self.assertFalse(VALIDATOR["valid"](previous, candidate.replace(":ro", ":rw")))
        self.assertFalse(VALIDATOR["valid"](previous, candidate + "\n"))
        self.assertFalse(VALIDATOR["valid"](candidate, candidate))
