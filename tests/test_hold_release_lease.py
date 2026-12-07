import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'hold_release_lease', ROOT / 'scripts/hold-release-lease.py')
LEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LEASE)


class LeaseDiagnosticTests(unittest.TestCase):
    def test_known_internal_failure_code_is_reported(self):
        self.assertEqual(LEASE.failure_code(RuntimeError('top_cache_lease_busy')),
                         'top_cache_lease_busy')
        self.assertEqual(LEASE.failure_code(Exception('proof_lease_timeout')),
                         'proof_lease_timeout')

    def test_arbitrary_exception_message_is_not_reported(self):
        secret = 'postgres://operator:private-token@db.internal/barbershop_platform'
        code = LEASE.failure_code(RuntimeError(secret))
        self.assertEqual(code, 'exception_RuntimeError')
        self.assertNotIn(secret, code)

    def test_database_sqlstate_is_reported_without_message(self):
        class DatabaseError(Exception):
            sqlstate = '08006'

        secret = 'password=private-token'
        code = LEASE.failure_code(DatabaseError(secret))
        self.assertEqual(code, 'database_sqlstate_08006')
        self.assertNotIn(secret, code)

    def test_unknown_error_reports_only_allowed_file_and_line(self):
        code = compile("raise RuntimeError('private-token')", "/secret/path/controller.py", "exec")
        try:
            exec(code, {})
        except RuntimeError as error:
            result = LEASE.failure_code(error)
        self.assertEqual(result, 'exception_RuntimeError_controller_1')


if __name__ == '__main__':
    unittest.main()
