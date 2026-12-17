"""Run independent backup scenarios alongside the rest of the infra checks."""
import subprocess
import sys
import tempfile
import unittest


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def main():
    suite = unittest.defaultTestLoader.discover("tests")
    local = unittest.TestSuite()
    worker = []
    backup_count = 0
    for test in cases(suite):
        # Each backup method owns its synthetic deployment. Two thirds of
        # these tests take about as long as the remaining suite.
        # Leave other fixtures (including Docker integration) together.
        if test.id().startswith("test_backup_restore.BackupRestoreTests."):
            use_worker = backup_count % 3 != 0
            backup_count += 1
            if use_worker:
                worker.append(test.id())
                continue
        local.addTest(test)

    if not worker or not local.countTestCases():
        raise SystemExit("Expected both backup scenarios and infrastructure tests")
    command = [sys.executable, "-B", "-m", "unittest", "-v", *worker]
    with tempfile.TemporaryFile(mode="w+") as log, subprocess.Popen(
        command, cwd="tests", stderr=log
    ) as process:
        result = unittest.TextTestRunner(verbosity=2).run(local)
        status = process.wait()
        log.seek(0)
        sys.stderr.write(log.read())
        return status != 0 or not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
