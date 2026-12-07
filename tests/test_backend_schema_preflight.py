import importlib.util
from pathlib import Path
import re
import sqlite3
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('cutover_preflight', ROOT / 'scripts/master-mono-dispatch-cutover.py')
CUTOVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CUTOVER)


class BackendSchemaPreflightTests(unittest.TestCase):
    def admitted(self, heads):
        deploy = (ROOT / 'scripts/deploy.sh').read_text()
        query = re.search(r'SELECT count\(\*\) = 1 AND count\(\*\) FILTER .*?FROM public\.alembic_version', deploy).group()
        query = query.replace('${source_schema}', CUTOVER.SOURCE).replace('${target_schema}', CUTOVER.HEAD)
        query = query.replace('public.alembic_version', 'alembic_version')
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE alembic_version (version_num TEXT)')
            db.executemany('INSERT INTO alembic_version VALUES (?)', [(head,) for head in heads])
            return bool(db.execute(query).fetchone()[0])

    def test_initial_and_already_current_single_heads_are_admitted(self):
        for head in (CUTOVER.SOURCE, CUTOVER.HEAD):
            with self.subTest(head=head):
                self.assertTrue(self.admitted([head]))

    def test_empty_unknown_duplicate_and_multiple_heads_are_rejected(self):
        for heads in ([], ['unknown'], [CUTOVER.SOURCE, CUTOVER.HEAD],
                      [CUTOVER.HEAD, CUTOVER.HEAD], [CUTOVER.SOURCE, 'unknown']):
            with self.subTest(heads=heads):
                self.assertFalse(self.admitted(heads))

    def test_read_only_schema_guard_precedes_lease_and_writer_stop(self):
        deploy = (ROOT / 'scripts/deploy.sh').read_text()
        guard = deploy.index('source_matches=')
        self.assertIn('default_transaction_read_only=on', deploy[guard:])
        self.assertLess(guard, deploy.index('\nstart_cutover_lease\n'))
        self.assertLess(guard, deploy.index('compose stop --timeout 90 booking-sms-reminders backend'))
        self.assertIn('[[ "${source_matches}" == t ]]', deploy)


if __name__ == '__main__':
    unittest.main()
