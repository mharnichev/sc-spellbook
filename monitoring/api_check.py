"""Offline validation of the collector boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prometheus_client import CollectorRegistry, Gauge, Histogram, generate_latest
from api_probe import JOBS, sanitize
import api_collect as collector

registry = CollectorRegistry()
g = Gauge('soulcuts_db_connections_checked_out', 'busy', ['pool'], registry=registry)
for pool in ('main', 'ingress'):
    g.labels(pool).set(1)
h = Histogram('soulcuts_http_request_duration_seconds', 'time',
              ['route', 'method', 'status_class'], registry=registry)
h.labels('/api/v1/products/{id}', 'GET', '2xx').observe(0.1)
raw = generate_latest(registry).decode()
clean = sanitize(raw)
assert len(set(JOBS)) == 22
assert {name for name in JOBS if name.startswith('shop-notices-')} == {
    'shop-notices-cleanup', 'shop-notices-attention', 'shop-notices-admin-telegram',
    'shop-notices-sms', 'shop-notices-email',
}
lag = Histogram('soulcuts_event_loop_lag_seconds', 'lag', registry=registry)
lag.observe(.01)
acquire = Histogram('soulcuts_db_request_acquire_seconds', 'acquire', ['pool'], registry=registry)
for pool in ('main', 'ingress'):
    acquire.labels(pool).observe(.02)
current = generate_latest(registry).decode()
assert 'soulcuts_event_loop_lag_seconds_count 1.0' in sanitize(current)
assert 'soulcuts_db_request_acquire_seconds_count{pool="main"}' in sanitize(current)
duration = Histogram('soulcuts_job_duration_seconds', 'duration', ['job', 'outcome'], registry=registry)
for job in JOBS:
    duration.labels(job, 'ok').observe(.5)
future = generate_latest(registry).decode()
for job in JOBS:
    assert f'worker_job="{job}"' in sanitize(future)
for job, outcome in (
    ('mono-checkbox-payment-receipt-scheduler', 'lease_busy'),
    ('booking-auto-completion-scheduler', 'not_eligible'),
    ('repeat-booking-scheduler', 'scanned'),
    ('repeat-booking-scheduler', 'scheduled_or_skipped'),
):
    sample = f'soulcuts_job_items_total{{job="{job}",outcome="{outcome}"}} 1\n'
    assert f'outcome="{outcome}"' in sanitize(raw + sample)
    try:
        sanitize(raw + sample.replace(job, 'sms-queue-worker'))
    except ValueError:
        continue
    raise AssertionError('accepted outcome on unrelated job')
for invalid in (
    'soulcuts_job_sql_statements_total{job="shop-notices-unknown"} 1',
    'soulcuts_job_sql_statements_total{job="unknown"} 1',
    'soulcuts_job_items_total{job="sms-queue-worker",outcome="secret"} 1',
    'soulcuts_job_polls_total{job="sms-queue-worker",result="busy",user="private"} 1',
    'soulcuts_job_stage_duration_seconds_count{job="sms-queue-worker",stage="unknown",outcome="ok"} 1',
    'soulcuts_job_provider_duration_seconds_count{job="sms-queue-worker",provider="url",outcome="ok"} 1',
    'soulcuts_db_request_acquire_seconds_count{pool="other"} 1',
    'soulcuts_event_loop_lag_seconds_count{request_id="private"} 1',
    'soulcuts_job_queue_ready{job="sms-queue-worker"} NaN',
    'soulcuts_unknown_count 1',
):
    try:
        sanitize(raw + invalid + '\n')
    except ValueError:
        continue
    raise AssertionError('unknown metric, value or label accepted')
assert '_bucket' in clean and '_created' not in clean
for bad in ('?token=secret', '123456', 'user@example.com'):
    try:
        sanitize(raw.replace('{id}', bad))
    except ValueError:
        continue
    raise AssertionError('unsafe label accepted')
with TemporaryDirectory() as d, patch.object(collector, 'ROOT', Path(d)):
    folder = Path(d) / 'spool/metrics'
    folder.mkdir(parents=True)
    target = folder / 'soulcuts_api.prom'
    with patch.object(collector, 'identity', return_value=['id', 'image']), \
            patch.object(collector, 'docker', return_value=clean) as runner:
        assert not collector.publish()
        assert '_bucket' in target.read_text()
        args = runner.call_args.args
        assert 'container:id' in args and '--cap-drop=ALL' in args and '--read-only' in args
        assert '--privileged' not in args and '-v' not in args
    with patch.object(collector, 'identity', side_effect=[['id', 'image'], ['new', 'image']]), \
            patch.object(collector, 'docker', return_value=clean):
        assert collector.publish()
        assert target.read_text() == 'soulcuts_api_probe_success 0\n'
