#!/usr/bin/env python3
"""Read-only SEO release/monitoring probe. Exit nonzero on a broken public surface."""
import argparse
import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

PRIVATE_PREFIXES = (
    '/booking', '/review', '/account', '/cabinet', '/admin', '/api',
    '/shop/cabinet', '/shop/checkout', '/shop/payment', '/shop/tracking', '/shop/favorites',
    '/blog/newsletter/unsubscribe',
)
SITEMAP_NAMESPACE = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
REQUIRED_SITEMAPS = {'/sitemap/barbershop.xml', '/blog/sitemap.xml', '/shop/sitemap-pages.xml'}
SHOP_SITEMAP_SHARD = re.compile(r'/shop/sitemap-(categories|products)-[1-9][0-9]*\.xml')
LOWER_HYPHENATED_SLUG = r'[a-z0-9]+(?:-[a-z0-9]+)*'
SECTION_SITEMAP_LEAF = re.compile(
    rf'/({LOWER_HYPHENATED_SLUG})/sitemap(?:-{LOWER_HYPHENATED_SLUG})?\.xml'
)
PUBLIC_SITEMAP_LEAF = re.compile(
    rf'(?:/sitemap/{LOWER_HYPHENATED_SLUG}\.xml|/{LOWER_HYPHENATED_SLUG}/sitemap(?:-{LOWER_HYPHENATED_SLUG})?\.xml)'
)


def sitemap_locations(body, origin, *, index=False, allow_empty=False):
    if len(body) > 50 * 1024 * 1024:
        raise ValueError('Sitemap exceeds the 50 MiB limit')
    namespace = SITEMAP_NAMESPACE
    root = ET.fromstring(body)
    root_tag, row_tag = ('sitemapindex', 'sitemap') if index else ('urlset', 'url')
    if root.tag != namespace + root_tag:
        raise ValueError(f'Expected a sitemap {root_tag}')
    locations = [node.text or '' for node in root.findall(f'{namespace}{row_tag}/{namespace}loc')]
    if (not allow_empty and not locations) or len(locations) != len(set(locations)):
        raise ValueError('Sitemap must contain unique public URLs')
    if len(locations) > 50_000:
        raise ValueError('Sitemap exceeds the 50,000 URL limit')
    expected_origin = urlsplit(origin)
    for location in locations:
        url = urlsplit(location)
        if (url.scheme, url.netloc) != (expected_origin.scheme, expected_origin.netloc):
            raise ValueError('Sitemap contains a noncanonical origin')
        if url.query or url.fragment or url.username or url.password:
            raise ValueError('Sitemap contains query parameters or credentials')
        if any(url.path == prefix or url.path.startswith(prefix + '/') for prefix in PRIVATE_PREFIXES):
            raise ValueError('Sitemap contains a private route')
        if not url.path.startswith('/'):
            raise ValueError('Sitemap must contain absolute canonical paths')
    return locations


def validate_sitemap(body, origin, *, blog=False, scope=None, allow_empty=False):
    locations = sitemap_locations(body, origin, allow_empty=allow_empty)
    scope = '/blog/' if blog else scope
    if scope and any(not urlsplit(location).path.startswith(scope) for location in locations):
        raise ValueError(f'Sitemap contains a route outside {scope}')
    return len(locations)


def validate_sitemap_index(body, origin):
    locations = sitemap_locations(body, origin, index=True)
    paths = {urlsplit(location).path for location in locations}
    if (not REQUIRED_SITEMAPS <= paths
            or '/shop/sitemap.xml' in paths
            or any(not PUBLIC_SITEMAP_LEAF.fullmatch(path) for path in paths)):
        raise ValueError('Sitemap index contains a missing or unexpected leaf')
    return locations


def probe_leaf(url, origin):
    status, headers, body = request(url)
    if status != 200 or 'xml' not in headers.get('content-type', ''):
        raise ValueError(f'Sitemap endpoint failed: {url} (HTTP {status})')
    path = urlsplit(url).path
    section = SECTION_SITEMAP_LEAF.fullmatch(path)
    scope = f'/{section[1]}/' if section else None
    shard = SHOP_SITEMAP_SHARD.fullmatch(path)
    if shard and shard[1] == 'products':
        scope = '/shop/products/'
    # A cached root index can briefly reference a bucket that has just emptied.
    count = validate_sitemap(body, origin, scope=scope, allow_empty=shard is not None)
    return {'check': 'sitemap', 'url': url, 'status': status, 'urls': count,
            'cache': headers.get('x-sitemap-freshness', 'not-reported')}


def request(url):
    # curl uses the host trust store and does not execute scripts or follow redirects.
    with tempfile.TemporaryDirectory(prefix='soulcuts-seo-') as directory:
        body_path = Path(directory) / 'body'
        headers_path = Path(directory) / 'headers'
        result = subprocess.run([
            'curl', '--silent', '--show-error', '--max-time', '20',
            '--proto', '=https,http', '--dump-header', str(headers_path),
            '--output', str(body_path), '--write-out', '%{http_code}', url,
        ], check=True, capture_output=True, text=True)
        headers = {}
        for line in headers_path.read_text().splitlines():
            if ':' in line:
                name, value = line.split(':', 1)
                headers[name.lower()] = value.strip()
        return int(result.stdout), headers, body_path.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default='https://soulcuts.com.ua')
    args = parser.parse_args()
    url = urlsplit(args.origin)
    if url.scheme != 'https' or not url.hostname or url.path not in ('', '/') or url.query or url.fragment or url.username or url.password or url.port:
        parser.error('--origin must be a public HTTPS origin without path, credentials or port')
    origin = f'https://{url.hostname}'
    host = url.hostname
    if host.startswith('www.'):
        parser.error('--origin must be the canonical host without www')
    checks = []
    for source in [f'https://www.{host}', f'http://{host}']:
        target = origin + '/services?seo_probe=1'
        status, headers, _ = request(source + '/services?seo_probe=1')
        if status not in (301, 308) or headers.get('location') != target:
            raise ValueError(f'Canonical redirect failed: {source} (HTTP {status})')
        checks.append({'check': 'canonical_redirect', 'origin': source, 'status': status})
    status, robots_headers, robots = request(origin + '/robots.txt')
    index_url = origin + '/sitemap.xml'
    lines = robots.decode('utf-8').splitlines()
    if status != 200 or 'Sitemap: ' + index_url not in lines:
        raise ValueError('robots.txt does not advertise the root sitemap index')
    cache_directives = {part.strip().lower() for part in robots_headers.get('cache-control', '').split(',')}
    if 'no-store' not in cache_directives:
        raise ValueError('robots.txt must disable CDN storage after a release')
    checks.append({'check': 'robots', 'status': status})
    status, headers, body = request(index_url)
    if status != 200 or 'xml' not in headers.get('content-type', ''):
        raise ValueError(f'Sitemap index endpoint failed (HTTP {status})')
    leaves = validate_sitemap_index(body, origin)
    checks.append({'check': 'sitemap_index', 'url': index_url, 'status': status, 'leaves': len(leaves),
                   'cache': headers.get('x-sitemap-freshness', 'not-reported')})
    with ThreadPoolExecutor(max_workers=4) as executor:
        checks.extend(executor.map(lambda leaf: probe_leaf(leaf, origin), leaves))
    degraded = any(check.get('cache') == 'stale' for check in checks)
    print(json.dumps({'success': not degraded, 'degraded': degraded, 'checks': checks}, ensure_ascii=False, indent=2))
    if degraded:
        raise SystemExit(2)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, ET.ParseError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({'success': False, 'error': str(error)}, ensure_ascii=False))
        raise SystemExit(1)
