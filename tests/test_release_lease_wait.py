from contextlib import ExitStack
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('release_lease_wait', ROOT / 'scripts/hold-release-lease.py')
LEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LEASE)


class ReleaseLeaseWaitTests(unittest.TestCase):
    def test_busy_entry_retries_then_closes_the_successful_context_once(self):
        first, second = MagicMock(), MagicMock()
        first.__enter__.side_effect = RuntimeError('reconciliation_lease_busy')
        second.__enter__.return_value = 'held'
        factory = MagicMock(side_effect=[first, second])
        with patch.object(LEASE.time, 'sleep') as sleep, ExitStack() as stack:
            self.assertEqual(LEASE.enter_paired_lease(stack, factory, ['psql'], 900), 'held')
            sleep.assert_called_once()
        self.assertEqual(factory.call_count, 2)
        second.__exit__.assert_called_once()

    def test_only_busy_entry_is_retried(self):
        for code in ('proof_lease_lost', 'proof_lease_timeout', 'wrong_release_database'):
            context = MagicMock()
            context.__enter__.side_effect = RuntimeError(code)
            factory = MagicMock(return_value=context)
            with self.subTest(code=code), patch.object(LEASE.time, 'sleep') as sleep, ExitStack() as stack:
                with self.assertRaisesRegex(RuntimeError, code):
                    LEASE.enter_paired_lease(stack, factory, ['psql'], 900)
                self.assertEqual(factory.call_count, 1)
                sleep.assert_not_called()

    def test_busy_wait_is_bounded_and_returns_no_lease(self):
        clock = [0]
        context = MagicMock()
        context.__enter__.side_effect = RuntimeError('reconciliation_lease_busy')
        with patch.object(LEASE.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(LEASE.time, 'sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
             ExitStack() as stack:
            with self.assertRaisesRegex(RuntimeError, 'reconciliation_lease_busy'):
                LEASE.enter_paired_lease(stack, MagicMock(return_value=context), ['psql'], 900)
        self.assertEqual(clock[0], 90)

    def test_error_after_entry_is_not_replayed(self):
        context = MagicMock()
        context.__exit__.return_value = False
        factory = MagicMock(return_value=context)
        with self.assertRaisesRegex(RuntimeError, 'reconciliation_lease_busy'):
            with ExitStack() as stack:
                LEASE.enter_paired_lease(stack, factory, ['psql'], 900)
                raise RuntimeError('reconciliation_lease_busy')
        self.assertEqual(factory.call_count, 1)
        context.__exit__.assert_called_once()

    def test_wait_still_precedes_all_cutover_mutations(self):
        deploy = (ROOT / 'scripts/deploy.sh').read_text()
        self.assertIn('attempt<120', deploy)
        self.assertLess(deploy.index('\nstart_cutover_lease\n'), deploy.index('"${CUTOVER}" prepare'))
        self.assertLess(deploy.index('\nstart_cutover_lease\n'), deploy.index('WRITERS_STOPPING=true'))


if __name__ == '__main__':
    unittest.main()
