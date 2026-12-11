import importlib.util
from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'hold_release_lease', ROOT / 'scripts/hold-release-lease.py')
LEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LEASE)


class LeaseDiagnosticTests(unittest.TestCase):
    def test_known_internal_failure_code_is_reported(self):
        self.assertEqual(LEASE.failure_code(RuntimeError('reconciliation_lease_busy')),
                         'reconciliation_lease_busy')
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


class _FakeClock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class _LeaseAttempt:
    def __init__(self, outcome):
        self.outcome = outcome
        self.closed = False

    def __enter__(self):
        if isinstance(self.outcome, BaseException):
            self.closed = True
            raise self.outcome
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.closed = True


class _LeaseFactory:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.attempts = []

    def __call__(self, argv, seconds):
        outcome = self.outcomes[min(len(self.attempts), len(self.outcomes) - 1)]
        attempt = _LeaseAttempt(outcome)
        self.attempts.append((argv, seconds, attempt))
        return attempt


class LeaseAcquisitionRetryTests(unittest.TestCase):
    def patched_clock(self, clock):
        return (
            mock.patch.object(LEASE.time, 'monotonic', side_effect=clock.monotonic),
            mock.patch.object(LEASE.time, 'sleep', side_effect=clock.sleep),
        )

    def test_retries_only_reconciliation_lease_busy_until_acquired(self):
        clock = _FakeClock()
        factory = _LeaseFactory([
            RuntimeError('reconciliation_lease_busy'),
            RuntimeError('reconciliation_lease_busy'),
            None,
        ])
        monotonic_patch, sleep_patch = self.patched_clock(clock)
        with monotonic_patch, sleep_patch:
            with ExitStack() as stack:
                lease = LEASE.acquire_lease(stack, factory, ['psql'], 900)
                self.assertEqual(clock.sleeps, [LEASE.LEASE_ACQUISITION_RETRY_INTERVAL_SECONDS] * 2)
                self.assertEqual(clock.now, 4)
                self.assertEqual(len(factory.attempts), 3)
                self.assertTrue(factory.attempts[0][2].closed)
                self.assertTrue(factory.attempts[1][2].closed)
                self.assertFalse(lease.closed)
        self.assertTrue(lease.closed)

    def test_reconciliation_lease_busy_exhausts_at_45_seconds(self):
        clock = _FakeClock()
        factory = _LeaseFactory([RuntimeError('reconciliation_lease_busy')])
        monotonic_patch, sleep_patch = self.patched_clock(clock)
        with monotonic_patch, sleep_patch:
            with ExitStack() as stack:
                with self.assertRaises(RuntimeError) as raised:
                    LEASE.acquire_lease(stack, factory, ['psql'], 900)
        self.assertEqual(raised.exception.args, ('reconciliation_lease_busy',))
        self.assertEqual(clock.now, LEASE.LEASE_ACQUISITION_RETRY_SECONDS)
        self.assertEqual(sum(clock.sleeps), LEASE.LEASE_ACQUISITION_RETRY_SECONDS)
        self.assertEqual(len(factory.attempts), 23)
        self.assertTrue(all(attempt.closed for _, _, attempt in factory.attempts))

    def test_unexpected_error_is_propagated_without_retry(self):
        clock = _FakeClock()
        error = RuntimeError('controller_startup_failed')
        factory = _LeaseFactory([error])
        monotonic_patch, sleep_patch = self.patched_clock(clock)
        with monotonic_patch, sleep_patch:
            with ExitStack() as stack:
                with self.assertRaises(RuntimeError) as raised:
                    LEASE.acquire_lease(stack, factory, ['psql'], 900)
        self.assertIs(raised.exception, error)
        self.assertEqual(len(factory.attempts), 1)
        self.assertEqual(clock.sleeps, [])
        self.assertTrue(factory.attempts[0][2].closed)

    def test_busy_code_with_extra_argument_is_not_retryable(self):
        clock = _FakeClock()
        error = RuntimeError(LEASE.RECONCILIATION_LEASE_BUSY, 'unexpected detail')
        factory = _LeaseFactory([error])
        monotonic_patch, sleep_patch = self.patched_clock(clock)
        with monotonic_patch, sleep_patch:
            with ExitStack() as stack:
                with self.assertRaises(RuntimeError) as raised:
                    LEASE.acquire_lease(stack, factory, ['psql'], 900)
        self.assertIs(raised.exception, error)
        self.assertEqual(len(factory.attempts), 1)
        self.assertEqual(clock.sleeps, [])


if __name__ == '__main__':
    unittest.main()
