"""Runs with no volumes, credentials, host capabilities or external redirects."""
import http.client
import re

from prometheus_client.parser import text_string_to_metric_families


def sanitize(raw):
    lines = []
    pools = set()
    for family in text_string_to_metric_families(raw):
        for sample in family.samples:
            name, labels = sample.name, sample.labels
            if name.endswith(('_sum', '_created')):
                continue
            if name == 'soulcuts_db_connections_checked_out':
                rules = {'pool': 'main|ingress'}
                pools.add(labels.get('pool'))
            elif re.fullmatch('soulcuts_db_query_duration_seconds_(bucket|count)', name):
                rules = {'pool': 'main|ingress', 'outcome': 'ok|error'}
            elif re.fullmatch('soulcuts_http_request_duration_seconds_(bucket|count)', name):
                rules = {'method': 'GET|HEAD|OPTIONS|POST|PATCH|DELETE|PUT|OTHER',
                         'route': r'unmatched|/(?:[A-Za-z_./{}:-]|v[0-9]){0,190}',
                         'status_class': '[1-5]xx|incomplete'}
            else:
                raise ValueError('unknown metric')
            if name.endswith('_bucket'):
                rules['le'] = r'\+Inf|[0-9.]+'
            if labels.keys() != rules.keys() or any(not re.fullmatch(rule, labels[k]) for k, rule in rules.items()):
                raise ValueError('invalid labels')
            fields = ','.join(f'{key}="{value}"' for key, value in sorted(labels.items()))
            lines.append(f'{name}{{{fields}}} {float(sample.value)}')
    if pools != {'main', 'ingress'} or len(lines) > 4000:
        raise ValueError('pool or series budget')
    return '\n'.join(lines)


if __name__ == '__main__':
    conn = http.client.HTTPConnection('127.0.0.1', 9299, timeout=5)
    conn.request('GET', '/metrics')
    response = conn.getresponse()
    data = response.read(2097153)
    if response.status != 200 or len(data) > 2097152:
        raise SystemExit(1)
    print(sanitize(data.decode()))
