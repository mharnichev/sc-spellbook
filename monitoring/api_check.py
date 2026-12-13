"""Offline validation of the collector boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prometheus_client import CollectorRegistry, Gauge, Histogram, generate_latest
from api_probe import sanitize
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
