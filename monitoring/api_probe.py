"""Runs with no volumes, credentials, host capabilities or external redirects."""
import http.client
import math
import re

from prometheus_client.parser import text_string_to_metric_families

JOBS = (
    'booking-auto-completion-scheduler',
    'booking-funnel-weekly-digest-scheduler',
    'brevo-contact-sync-scheduler',
    'campaign-run-scheduler',
    'checkout-reminder-scheduler',
    'customer-activity-notification-scheduler',
    'master-schedule-reminder-scheduler',
    'mono-checkbox-payment-receipt-scheduler',
    'nova-poshta-directory-scheduler',
    'nova-poshta-tracking-scheduler',
    'product-top-cache-scheduler',
    'repeat-booking-scheduler',
    'review-request-scheduler',
    'service-popularity-cache-scheduler',
    'shop-notices-cleanup',
    'shop-notices-attention',
    'shop-notices-admin-telegram',
    'shop-notices-sms',
    'shop-notices-email',
    'sms-delivery-status-scheduler',
    'sms-queue-worker',
    'waitlist-offer-scheduler',
)
JOB = '|'.join(JOBS)
JOB_OUTCOMES = {
    'mono-checkbox-payment-receipt-scheduler': ('lease_busy',),
    'booking-auto-completion-scheduler': ('not_eligible',),
    'repeat-booking-scheduler': ('scanned', 'scheduled_or_skipped'),
}
POOL = 'main|ingress'
OWNER = {'pool': POOL, 'job': JOB + '|other'}
TIMER = {'job': JOB, 'outcome': 'ok|error|cancelled'}
HISTOGRAMS = {
    'soulcuts_event_loop_lag_seconds': {},
    'soulcuts_db_request_acquire_seconds': {'pool': POOL},
    'soulcuts_db_connection_hold_seconds': OWNER,
    'soulcuts_job_duration_seconds': TIMER,
    'soulcuts_job_provider_duration_seconds': {
        **TIMER, 'provider': 'brevo|smsclub|telegram|nova_poshta_directory|nova_poshta_tracking|smtp'},
    'soulcuts_job_stage_duration_seconds': {
        **TIMER, 'stage': 'expire_requests|send_due|sync_delivery|expire_holds'},
}
EXTRA = {
    **{f'{base}_{suffix}': rules for base, rules in HISTOGRAMS.items() for suffix in ('bucket', 'count')},
    'soulcuts_db_connections_checked_out_by_job': OWNER,
    'soulcuts_job_sql_statements_total': {'job': JOB},
    'soulcuts_job_last_success_timestamp_seconds': {'job': JOB},
    'soulcuts_job_queue_ready': {'job': JOB},
    'soulcuts_job_queue_oldest_age_seconds': {'job': JOB},
    'soulcuts_job_queue_sample_timestamp_seconds': {'job': JOB},
    'soulcuts_job_polls_total': {'job': JOB, 'result': 'busy|empty'},
    'soulcuts_job_items_total': {
        'job': JOB,
        'outcome': ('provider_success|provider_failure|selected|requests_expired|offers_sent|delivery_updated|'
                    'reoffered|recovered|defer|retry|skipped|uncertain|failed|accepted|delivered|updated|'
                    'dispatched|suppressed|cancelled|dry_run|sent|runs_selected|messages_selected')},
}


def sanitize(raw):
    lines = []
    pools = set()
    for family in text_string_to_metric_families(raw):
        for sample in family.samples:
            name, labels = sample.name, sample.labels
            if name.endswith(('_sum', '_created')):
                continue
            if name in EXTRA:
                rules = EXTRA[name].copy()
                if name == 'soulcuts_job_items_total':
                    for outcome in JOB_OUTCOMES.get(labels.get('job'), ()):
                        rules['outcome'] += '|' + outcome
            elif name == 'soulcuts_db_connections_checked_out':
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
            if not math.isfinite(sample.value) or sample.value < 0:
                raise ValueError('invalid value')
            # Prometheus assigns job to the scrape target, not the application task.
            fields = ','.join(f'{("worker_job" if key == "job" else key)}="{value}"'
                              for key, value in sorted(labels.items()))
            lines.append(name + ('{' + fields + '}' if fields else '') + f' {float(sample.value)}')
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
