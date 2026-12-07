from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/deploy-production.yml').read_text()


def job_block(name):
    match = re.search(rf'(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)', WORKFLOW)
    if not match:
        raise AssertionError(f'Missing workflow job: {name}')
    return match.group(1)


def run_script(job):
    lines = job.splitlines()
    start = lines.index('        run: |') + 1
    body = []
    for line in lines[start:]:
        if line and not line.startswith('          '):
            break
        body.append(line[10:] if line.startswith('          ') else '')
    return '\n'.join(body)


class ProductionDiagnosticsWorkflowTests(unittest.TestCase):
    def test_diagnose_dispatch_skips_deploy_job(self):
        deploy = job_block('deploy')
        diagnose = job_block('diagnose')
        self.assertRegex(deploy, r"(?m)^    if: github\.event_name == 'push' \|\| inputs\.operation == 'deploy'$")
        self.assertRegex(diagnose, r"(?m)^    if: github\.event_name == 'workflow_dispatch' && inputs\.operation == 'diagnose'$")

    def test_diagnostic_job_uses_narrow_secret_scope_and_runner_cleanup(self):
        diagnose = job_block('diagnose')
        script = run_script(diagnose)
        self.assertIn('environment: production', diagnose)
        self.assertIn('permissions: {}', diagnose)
        self.assertNotIn('actions/checkout', diagnose)
        self.assertIn('trap \'rm -f "$key_file" "$known_hosts_file"\' EXIT', script)
        self.assertIn('unset SSH_KEY KNOWN_HOSTS', script)
        self.assertNotIn('echo "$SSH_KEY"', script)
        self.assertIn('StrictHostKeyChecking=yes', script)
        self.assertIn("<<'REMOTE'", script)

    def test_remote_diagnostic_contains_only_read_operations(self):
        script = run_script(job_block('diagnose'))
        start = script.index("<<'REMOTE'\n") + len("<<'REMOTE'\n")
        end = script.index('\nREMOTE', start)
        remote = script[start:end]

        forbidden = (
            r'\brsync\b', r'\bmkdir\b', r'\bcp\b', r'\bmv\b', r'\btouch\b',
            r'\bdocker\s+login\b', r'\bdocker\s+compose\s+(pull|up|stop|down)\b',
            r'\bpg_dump\b', r'\bpg_restore\b', r'\bpg_try_advisory_lock\b',
            r'\bpg_advisory_lock\b', r'\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE)\b',
        )
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, remote, re.IGNORECASE))

        self.assertIn('docker ps -a', remote)
        self.assertIn("docker inspect --format '{{.State.Status}}|{{.RestartCount}}|{{.Image}}'", remote)
        self.assertIn('BEGIN READ ONLY;', remote)
        sql_start = remote.index("<<'SQL'\n") + len("<<'SQL'\n")
        sql_end = remote.index('\nSQL', sql_start)
        sql = remote[sql_start:sql_end]
        self.assertRegex(sql, r'(?m)^SELECT ')
        self.assertIn('FROM pg_locks', sql)
        self.assertIn('LEFT JOIN pg_stat_activity AS a ON a.pid = l.pid', sql)
        self.assertIn("SELECT 'advisory_lock_rows_truncated=' || (count(*) > 32)::text", sql)
        self.assertIn('l.classid = 1396919372::oid', sql)
        self.assertIn('l.objid IN (1, 13)', sql)
        for field in ('a.state', 'a.backend_type', 'a.xact_start', 'a.query_start'):
            self.assertIn(field, sql)
        for private_field in ('application_name', 'client_addr', 'usename'):
            self.assertNotIn(private_field, sql)
        self.assertIsNone(re.search(r'\bquery\b', sql, re.IGNORECASE))

    def test_release_lock_and_recovery_marker_are_boolean_only(self):
        script = run_script(job_block('diagnose'))
        start = script.index("<<'REMOTE'\n") + len("<<'REMOTE'\n")
        end = script.index('\nREMOTE', start)
        remote = script[start:end]

        self.assertIn('release_lock_present=true', remote)
        self.assertIn('release_lock_present=false', remote)
        self.assertIn('recovery_marker_present=true', remote)
        self.assertIn('recovery_marker_present=false', remote)
        self.assertNotRegex(remote, r'(?m)^\s*(cat|sed|awk)\s+.*(release\.lock|backend-recovery-required)')

    def test_missing_critical_diagnostic_data_marks_partial_and_fails(self):
        script = run_script(job_block('diagnose'))
        remote_start = script.index("<<'REMOTE'\n") + len("<<'REMOTE'\n")
        remote_end = script.index('\nREMOTE', remote_start)
        remote = script[remote_start:remote_end]

        self.assertIn('mark_partial critical', remote)
        self.assertIn("printf 'diagnostic_status=%s\\n' \"$diagnostic_status\"", remote)
        self.assertIn('if [[ "$critical_failure" == true ]]; then exit 1; fi', remote)
        self.assertIn("printf 'current_release=unavailable\\n'", remote)
        self.assertIn("printf 'database_lease_state=unavailable\\n'", remote)


if __name__ == '__main__':
    unittest.main()
