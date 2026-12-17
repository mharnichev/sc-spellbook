"""Run independent backup scenarios alongside the rest of the infra checks."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import unittest


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def run_backup(names):
    command = [sys.executable, "-B", "-m", "unittest", "-v", *names]
    return subprocess.run(command, cwd="tests", stderr=subprocess.PIPE, text=True)


def main():
    suite = unittest.defaultTestLoader.discover("tests")
    local = unittest.TestSuite()
    backup = []
    for test in cases(suite):
        # Each backup method owns its synthetic deployment. Keep real Docker
        # integration and all other fixtures together in the main process.
        if test.id().startswith("test_backup_restore.BackupRestoreTests."):
            backup.append(test.id())
        else:
            local.addTest(test)

    if not backup or not local.countTestCases():
        raise SystemExit("Expected both backup scenarios and infrastructure tests")
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(run_backup, names) for names in (backup[::2], backup[1::2]) if names]
        failed = not unittest.TextTestRunner(verbosity=2).run(local).wasSuccessful()
        for worker in workers:
            result = worker.result()
            sys.stderr.write(result.stderr)
            failed |= result.returncode != 0
    return failed


if __name__ == "__main__":
    sys.exit(main())
